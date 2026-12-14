import importlib.util
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
FIXTURE = Path(__file__).parent / "fixtures" / "full-sample-qb.IIF"
CASES = TOOLS / "match_eval_cases.json"


def load_tool():
    spec = importlib.util.spec_from_file_location("match_eval", TOOLS / "match_eval.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["match_eval"] = module
    spec.loader.exec_module(module)
    return module


tool = load_tool()


def test_sample_list_matches_the_fixture_lists():
    candidates = tool.candidates_from_lists(FIXTURE)
    cases = tool.load_cases(CASES, candidates)
    assert len(cases) >= 40
    assert {c["kind"] for c in cases} == {"vendor", "customer", "expense_account"}
    assert any(c["answer"] is None for c in cases) and any(c["difficulty"] == "hard" for c in cases)


def test_bad_answer_is_rejected(tmp_path):
    candidates = tool.candidates_from_lists(FIXTURE)
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([{"id": "x", "description": "d", "kind": "vendor", "answer": "Nobody", "difficulty": "easy"}]))
    with pytest.raises(ValueError, match="not an active vendor"):
        tool.load_cases(path, candidates)


def test_missing_field_and_unknown_kind_are_rejected(tmp_path):
    candidates = tool.candidates_from_lists(FIXTURE)
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([{"id": "x", "kind": "vendor", "answer": None, "difficulty": "easy"}]))
    with pytest.raises(ValueError, match="missing description"):
        tool.load_cases(path, candidates)
    path.write_text(json.dumps([{"id": "x", "description": "d", "kind": "bank", "answer": None, "difficulty": "easy"}]))
    with pytest.raises(ValueError, match="unknown kind"):
        tool.load_cases(path, candidates)


def result(case_id, answer, choice, confidence, error=""):
    return tool.Result(case_id, answer, choice, confidence, 0.1, 0.01, error)


def test_score_counts_automatic_correct_wrong_and_abstentions():
    results = [
        result("a", "X", "X", 0.95),   # automatic and right
        result("b", "Y", "Z", 0.90),   # automatic and wrong
        result("c", "X", "X", 0.40),   # below threshold: missed
        result("d", None, None, 0.0),  # abstained, correctly
        result("e", None, "Q", 0.99),  # automatic but no answer exists: wrong
    ]
    s = tool.score(results, 85)
    assert (s["automatic"], s["correct_automatic"], s["wrong_automatic"]) == (3, 1, 2)
    assert (s["missed"], s["correct_abstain"]) == (1, 1)
    assert s["coverage"] == pytest.approx(3 / 5)
    assert s["precision"] == pytest.approx(1 / 3)
    assert s["useful"] == pytest.approx(2 / 5)


def test_score_precision_is_none_without_automatic_matches():
    s = tool.score([result("a", "X", None, 0.0)], 85)
    assert s["precision"] is None and s["automatic"] == 0


def test_report_lists_every_method_and_disagreements():
    cases = [{"id": "a", "description": "ACME", "kind": "vendor", "answer": "X", "difficulty": "easy"},
             {"id": "b", "description": "ZETA", "kind": "vendor", "answer": "Y", "difficulty": "hard"}]
    results = {
        "decision": [result("a", "X", "X", 0.95), result("b", "Y", "Y", 0.9)],
        "chat": [result("a", "X", "X", 0.9), result("b", "Y", "Z", 0.9)],
    }
    text = tool.report(results, cases, 85)
    assert "| decision |" in text and "| chat |" in text
    assert "## Disagreements" in text and "| b | ZETA |" in text
    assert "| a |" not in text.split("## Disagreements")[1]


def test_decision_method_maps_no_match_to_none():
    from conftest import FakeDecider

    candidates = {"vendor": ["Acme Supply"], "customer": [], "expense_account": []}
    cases = [{"id": "a", "description": "ZZTOP", "kind": "vendor", "answer": None, "difficulty": "easy"}]
    decider = FakeDecider({"ZZTOP": (tool.NO_MATCH_OPTION, 0.9)})
    [r] = tool.run_decision(cases, candidates, decider)
    assert r.choice is None and r.confidence == pytest.approx(0.9)


def test_decision_errors_are_recorded_not_raised():
    class Broken:
        def choose(self, *args):
            raise RuntimeError("down")

    candidates = {"vendor": ["Acme Supply"], "customer": [], "expense_account": []}
    cases = [{"id": "a", "description": "ZZTOP", "kind": "vendor", "answer": "Acme Supply", "difficulty": "easy"}]
    [r] = tool.run_decision(cases, candidates, Broken())
    assert r.choice is None and r.error == "down"


def test_dry_run_needs_no_keys(capsys):
    assert tool.main(["--dry-run"]) == 0
    assert "45 cases" in capsys.readouterr().out


def test_tool_methods_exclude_embedding():
    assert tool.METHODS == ("decision", "chat")


def test_chat_model_and_prices_fallback_and_dedicated():
    from types import SimpleNamespace

    fallback = SimpleNamespace(
        chat_model="", ocr_model="vision", chat_input_price_per_million=1.0,
        chat_output_price_per_million=2.0, input_price_per_million=3.0, output_price_per_million=15.0,
    )
    assert tool.chat_model_and_prices(fallback) == ("vision", 3.0, 15.0)

    dedicated = SimpleNamespace(
        chat_model="text-model", ocr_model="vision", chat_input_price_per_million=1.0,
        chat_output_price_per_million=2.0, input_price_per_million=3.0, output_price_per_million=15.0,
    )
    assert tool.chat_model_and_prices(dedicated) == ("text-model", 1.0, 2.0)
