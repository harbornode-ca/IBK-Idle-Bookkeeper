"""Compares matching methods on the labelled sample list in tools/match_eval_cases.json.

Methods:
  decision   a Choice question to the Decisions API (decision-model, e.g. typesafe/jev-1.14)
  chat       a JSON answer from the chat model (chat-model, or ocr-model when blank), with self-reported confidence

Every method sees the same description and the same active candidates from the QuickBooks lists.
A result counts as automatic only when its confidence reaches match-threshold (percent).

Usage:
  uv run python tools/match_eval.py --dry-run          check the cases and candidates, no API calls
  uv run python tools/match_eval.py                    run both methods against config.toml
  uv run python tools/match_eval.py --methods decision,chat --out report.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from ibk.config import Config, load_config  # noqa: E402
from ibk.services import qb_lists  # noqa: E402
from ibk.services.decisions import DecisionClient  # noqa: E402
from ibk.services.iif import parse  # noqa: E402
from ibk.services.matching import KIND_LABELS, NO_MATCH_OPTION  # noqa: E402
from ibk.services.pricing import cost_for  # noqa: E402

DEFAULT_CASES = Path(__file__).resolve().parent / "match_eval_cases.json"
DEFAULT_LISTS = ROOT / "tests" / "fixtures" / "full-sample-qb.IIF"
DEFAULT_CONFIG = ROOT / "dev-files" / "config.toml"
KINDS = ("vendor", "customer", "expense_account")
METHODS = ("decision", "chat")


@dataclass
class Result:
    case_id: str
    answer: str | None
    choice: str | None
    confidence: float  # 0..1
    seconds: float
    cost: float
    error: str = ""


def load_cases(path: Path, candidates: dict[str, list[str]]) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    for case in cases:
        for key in ("id", "description", "kind", "answer", "difficulty"):
            if key not in case:
                raise ValueError(f"case {case.get('id', '?')} is missing {key}")
        if case["kind"] not in KINDS:
            raise ValueError(f"case {case['id']} has an unknown kind {case['kind']}")
        if case["answer"] is not None and case["answer"] not in candidates[case["kind"]]:
            raise ValueError(f"case {case['id']} answer {case['answer']!r} is not an active {case['kind']} in the lists")
    return cases


def candidates_from_lists(path: Path) -> dict[str, list[str]]:
    """Active names per case kind. The kinds match the QuickBooks list kinds one for one."""
    items = qb_lists.extract_items(parse(path.read_bytes()))
    return {kind: sorted(item.name for item in items if item.active and item.kind == kind) for kind in KINDS}


def run_decision(cases: list[dict], candidates: dict[str, list[str]], client: DecisionClient) -> list[Result]:
    results = []
    for case in cases:
        options = candidates[case["kind"]] + [NO_MATCH_OPTION]
        label = KIND_LABELS[case["kind"]]
        started = time.perf_counter()
        error, cost = "", 0.0
        try:
            choice = client.choose(
                f"Bank or card description: {case['description']}",
                f"Which {label} does this bank or card description most likely refer to? "
                f"Choose '{NO_MATCH_OPTION}' if none of the options fits.",
                options,
            )
            name, confidence, cost = choice.name, choice.confidence, choice.cost_usd
        except Exception as exc:  # one failed call must not stop the comparison
            name, confidence, error, cost = None, 0.0, str(exc), 0.0
        elapsed = time.perf_counter() - started
        name = None if name in (None, NO_MATCH_OPTION) else name
        results.append(Result(case["id"], case["answer"], name, confidence, elapsed, cost, error))
    return results


CHAT_SYSTEM = (
    "You match bank and credit card descriptions to a list of options. Reply with only a JSON object: "
    '{"choice": <one option copied exactly, or "none">, "confidence": <integer 0-100>}. No other text.'
)


def chat_model_and_prices(config: Config) -> tuple[str, float, float]:
    """Dedicated chat-model settings when set; otherwise the OCR model and its prices."""
    dedicated = bool(config.chat_model.strip()) and not config.chat_model.strip().startswith("put-")
    model = config.chat_model if dedicated else config.ocr_model
    input_price = (
        config.chat_input_price_per_million
        if dedicated and config.chat_input_price_per_million is not None
        else config.input_price_per_million
    )
    output_price = (
        config.chat_output_price_per_million
        if dedicated and config.chat_output_price_per_million is not None
        else config.output_price_per_million
    )
    return model, input_price, output_price


def run_chat(cases: list[dict], candidates: dict[str, list[str]], config: Config) -> list[Result]:
    chat_model, input_price, output_price = chat_model_and_prices(config)
    url = config.api_endpoint.rstrip("/") + "/chat/completions"
    http = httpx.Client(timeout=120, headers={"Authorization": f"Bearer {config.api_key}"})
    results = []
    for case in cases:
        options = candidates[case["kind"]]
        label = KIND_LABELS[case["kind"]]
        prompt = (
            f"Description: {case['description']}\nMatch it to one {label}, or say none.\n"
            "Options:\n" + "\n".join(f"- {o}" for o in options)
        )
        started = time.perf_counter()
        error, name, confidence, cost = "", None, 0.0, 0.0
        try:
            response = http.post(url, json={
                "model": chat_model,
                "temperature": 0,
                "messages": [{"role": "system", "content": CHAT_SYSTEM}, {"role": "user", "content": prompt}],
            })
            response.raise_for_status()
            payload = response.json()
            text = payload["choices"][0]["message"]["content"]
            match = re.search(r"\{.*\}", text, re.S)
            answer = json.loads(match.group(0)) if match else {}
            choice = str(answer.get("choice", "none"))
            name = choice if choice in options else None
            confidence = max(0.0, min(100.0, float(answer.get("confidence", 0)))) / 100
            usage = payload.get("usage") or {}
            if isinstance(usage.get("cost"), (int, float)):
                cost = float(usage["cost"])
            else:
                cost = cost_for(
                    int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)),
                    input_price, output_price,
                )
        except Exception as exc:
            error = str(exc)
        elapsed = time.perf_counter() - started
        results.append(Result(case["id"], case["answer"], name, confidence, elapsed, cost, error))
    return results


def score(results: list[Result], threshold_percent: float) -> dict:
    """Counts automatic matches and how many were right, and abstentions and misses."""
    total = len(results)
    automatic = [r for r in results if r.choice is not None and r.confidence * 100 >= threshold_percent]
    correct_auto = [r for r in automatic if r.choice == r.answer]
    abstained = [r for r in results if r not in automatic]
    correct_abstain = [r for r in abstained if r.answer is None]
    return {
        "total": total,
        "automatic": len(automatic),
        "correct_automatic": len(correct_auto),
        "wrong_automatic": len(automatic) - len(correct_auto),
        "missed": sum(1 for r in abstained if r.answer is not None),
        "correct_abstain": len(correct_abstain),
        "errors": sum(1 for r in results if r.error),
        "coverage": len(automatic) / total if total else 0.0,
        "precision": len(correct_auto) / len(automatic) if automatic else None,
        "useful": (len(correct_auto) + len(correct_abstain)) / total if total else 0.0,
        "cost": sum(r.cost for r in results),
        "seconds_per_row": sum(r.seconds for r in results) / total if total else 0.0,
    }


def by_difficulty(results: list[Result], cases: list[dict], threshold: float) -> dict[str, dict]:
    difficulty = {c["id"]: c["difficulty"] for c in cases}
    return {
        level: score([r for r in results if difficulty[r.case_id] == level], threshold)
        for level in ("easy", "hard")
    }


def report(results_by_method: dict[str, list[Result]], cases: list[dict], threshold: float) -> str:
    lines = [
        f"# Matching comparison ({len(cases)} cases, threshold {threshold:.0f}%)",
        "",
        "| Method | Automatic | Correct auto | Wrong auto | Precision | Missed | Correct abstain | Useful | Cost | Sec/row | Errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for method, results in results_by_method.items():
        s = score(results, threshold)
        precision = "n/a" if s["precision"] is None else f"{s['precision']:.0%}"
        cost_text = f"${s['cost']:.6f}" if s["cost"] < 0.01 else f"${s['cost']:.4f}"
        lines.append(
            f"| {method} | {s['automatic']} ({s['coverage']:.0%}) | {s['correct_automatic']} | {s['wrong_automatic']} | "
            f"{precision} | {s['missed']} | {s['correct_abstain']} | {s['useful']:.0%} | "
            f"{cost_text} | {s['seconds_per_row']:.2f} | {s['errors']} |"
        )
    lines += ["", "## By difficulty", "", "| Method | Level | Useful | Wrong auto | Missed |", "|---|---|---|---|---|"]
    for method, results in results_by_method.items():
        for level, s in by_difficulty(results, cases, threshold).items():
            lines.append(f"| {method} | {level} | {s['useful']:.0%} | {s['wrong_automatic']} | {s['missed']} |")
    lines += ["", "## Disagreements", "", "| Case | Description | Answer | " + " | ".join(results_by_method) + " |",
              "|---|---|---|" + "---|" * len(results_by_method)]
    descriptions = {c["id"]: c["description"] for c in cases}
    for index, case in enumerate(cases):
        picks = [results_by_method[m][index].choice for m in results_by_method]
        if len(set(picks)) > 1 or any(p != case["answer"] for p in picks):
            cells = [f"{results_by_method[m][index].choice or '—'} ({results_by_method[m][index].confidence:.0%})" for m in results_by_method]
            lines.append(f"| {case['id']} | {descriptions[case['id']]} | {case['answer'] or '—'} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--lists", type=Path, default=DEFAULT_LISTS, help="QuickBooks lists IIF that define the candidates")
    parser.add_argument("--methods", default=",".join(METHODS))
    parser.add_argument("--out", type=Path, help="write the report here as well as printing it")
    parser.add_argument("--dry-run", action="store_true", help="check cases and candidates without calling any API")
    args = parser.parse_args(argv)

    candidates = candidates_from_lists(args.lists)
    cases = load_cases(args.cases, candidates)
    counts = {kind: len(names) for kind, names in candidates.items()}
    print(f"{len(cases)} cases; candidates {counts}")
    if args.dry_run:
        return 0

    config = load_config(args.config)
    methods = [m.strip() for m in args.methods.split(",") if m.strip()]
    unknown = set(methods) - set(METHODS)
    if unknown:
        parser.error(f"unknown methods: {', '.join(sorted(unknown))}")
    results: dict[str, list[Result]] = {}
    if "decision" in methods:
        results["decision"] = run_decision(cases, candidates, DecisionClient(config.decisions_url, config.api_key, config.decision_model))
    if "chat" in methods:
        results["chat"] = run_chat(cases, candidates, config)

    text = report(results, cases, float(config.match_threshold))
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
