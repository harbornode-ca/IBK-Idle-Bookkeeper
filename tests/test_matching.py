import pytest

from conftest import FakeDecider
from ibk.services import qb_imports, qb_settings, transactions
from ibk.services import statements as service
from ibk.services.clients import create_client
from ibk.services.decisions import Choice
from ibk.services.ai_errors import AIServiceError
from ibk.services.matching import AIServices, Matcher, learn, learn_type
from ibk.services.chat_matching import ChatMatchingClient
from ibk.services.decisions import DecisionClient
from ibk.services.matching import NO_MATCH_OPTION
from helpers import fixture_bytes, pdf_bytes
import httpx

VENDORS = ["Accounting Cycle", "Rick's Office Superstore", "Dan's Auto Emporium"]


@pytest.fixture
def client_id(db, tmp_path):
    client = create_client(db, "Matching").id
    upload = qb_imports.analyze_upload(db, tmp_path / "up", 50 * 1024 * 1024, client, "QB", "lists.iif", fixture_bytes())
    qb_imports.apply_import(db, client, upload)
    return client


def ai(decider=None, threshold=85.0, method="decision"):
    return AIServices(decider=decider, threshold=threshold, method=method)


def test_learned_rule_wins_with_score_100(db, client_id):
    learn(db, client_id, "vendor", "POS RICKS OFFICE SUPERSTORE 55", "Rick's Office Superstore")
    found = Matcher(db, client_id).suggest("vendor", "POS RICKS OFFICE SUPERSTORE 99", VENDORS)
    assert (found.target, found.source, found.score) == ("Rick's Office Superstore", "learned", 100.0)


def test_name_match_is_next_and_unscored(db, client_id):
    found = Matcher(db, client_id, ai()).suggest("vendor", "DANS AUTO EMPORIUM 12", VENDORS)
    assert (found.target, found.source) == ("Dan's Auto Emporium", "name")


def test_decision_choice_fills_when_confident(db, client_id):
    decider = FakeDecider({"ZZTOP": ("Accounting Cycle", 0.91)})
    found = Matcher(db, client_id, ai(decider=decider)).suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    assert (found.target, found.source) == ("Accounting Cycle", "ai")
    assert found.score == pytest.approx(91.0)


def test_decision_below_threshold_or_refused_is_not_filled(db, client_id):
    low = FakeDecider({"ZZTOP": ("Accounting Cycle", 0.6)})
    assert Matcher(db, client_id, ai(decider=low)).suggest("vendor", "ZZTOP BILLING", VENDORS) is None
    refused = FakeDecider({"ZZTOP": (None, 0.0)})
    assert Matcher(db, client_id, ai(decider=refused)).suggest("vendor", "ZZTOP BILLING", VENDORS) is None


def test_decision_answer_outside_the_list_is_ignored(db, client_id):
    decider = FakeDecider({"ZZTOP": ("Made Up Vendor", 0.99)})
    assert Matcher(db, client_id, ai(decider=decider)).suggest("vendor", "ZZTOP BILLING", VENDORS) is None


def test_service_failure_falls_back_to_rules(db, client_id):
    matcher = Matcher(db, client_id, ai(decider=FakeDecider({}, fail=True)))
    assert matcher.suggest("vendor", "ZZTOP BILLING", VENDORS) is None
    found = matcher.suggest("vendor", "DANS AUTO EMPORIUM", VENDORS)
    assert found.source == "name"


def test_refresh_replaces_auto_values_and_keeps_manual_ones(db, client_id, tmp_path):
    descriptions = ["RICKS OFFICE SUPERSTORE 55", "RICKS OFFICE SUPERSTORE 77", "RICKS OFFICE SUPERSTORE 99", "RICKS OFFICE SUPERSTORE 11"]
    payload = {"transactions": [{"date": "2026-11-0%d" % (i + 1), "description": d, "amount": -10.0 - i} for i, d in enumerate(descriptions)]}
    from conftest import FakeExtractor

    [statement] = service.create_uploads(db, tmp_path / "up", 50 * 1024 * 1024, client_id, "Chequing", "R", [("a.pdf", pdf_bytes())])
    service.process(db, statement, FakeExtractor(payload), "", ai())
    rows = service.review_page(db, client_id, statement).rows
    assert all(r.vendor == "Rick's Office Superstore" for r in rows)
    assert all("Vendor: name in description" in r.match_note for r in rows)

    def form(row, vendor):
        return {"txn_type": "expense", "txn_date": row.txn_date, "amount": row.amount, "description": row.description,
                "vendor": vendor, "expense_account": "", "tax_code": ""}

    manual = rows[3]
    service.update_transaction(db, client_id, statement, manual.id, form(manual, "Accounting Cycle"), ai())
    service.update_transaction(db, client_id, statement, rows[0].id, form(rows[0], "Accounting Cycle"), ai())

    after = {r.id: r for r in service.review_page(db, client_id, statement).rows}
    assert after[rows[1].id].vendor == "Accounting Cycle"
    assert after[rows[2].id].vendor == "Accounting Cycle"
    assert after[rows[3].id].vendor == "Accounting Cycle"
    assert "learned" in after[rows[1].id].match_note
    assert after[rows[1].id].auto_fields == {"vendor": True}
    assert after[rows[3].id].auto_fields == {}


def test_manual_value_survives_a_refresh(db, client_id, tmp_path):
    from conftest import FakeExtractor

    payload = {"transactions": [
        {"date": "2026-11-01", "description": "RICKS OFFICE SUPERSTORE 55", "amount": -10.0},
        {"date": "2026-11-02", "description": "RICKS OFFICE SUPERSTORE 77", "amount": -11.0},
    ]}
    [statement] = service.create_uploads(db, tmp_path / "up", 50 * 1024 * 1024, client_id, "Chequing", "R", [("a.pdf", pdf_bytes())])
    service.process(db, statement, FakeExtractor(payload), "", ai())
    first, second = service.review_page(db, client_id, statement).rows
    form = {"txn_type": "expense", "txn_date": first.txn_date, "amount": first.amount, "description": first.description,
            "vendor": "Dan's Auto Emporium", "expense_account": "", "tax_code": ""}
    service.update_transaction(db, client_id, statement, first.id, form, ai())
    after = {r.id: r for r in service.review_page(db, client_id, statement).rows}
    assert after[first.id].vendor == "Dan's Auto Emporium"
    assert "set by you" in after[first.id].match_note


def _set_vendor_defaults(db, client_id, vendor, expense, tax):
    item = next(i for i in qb_settings.items(db, client_id, "vendors") if i.name == vendor)
    qb_settings.set_vendor_defaults(db, client_id, item.id, expense, tax)


def test_vendor_defaults_fill_on_initial_analysis(db, client_id, tmp_path):
    from conftest import FakeExtractor

    lists = transactions.load_lists(db, client_id)
    expense, tax = lists.active_names("expense_account")[0], lists.active_tax_codes()[0]
    _set_vendor_defaults(db, client_id, "Rick's Office Superstore", expense, tax)

    payload = {"transactions": [{"date": "2026-11-01", "description": "RICKS OFFICE SUPERSTORE 55", "amount": -10.0}]}
    [statement] = service.create_uploads(db, tmp_path / "up", 50 * 1024 * 1024, client_id, "Chequing", "R", [("a.pdf", pdf_bytes())])
    service.process(db, statement, FakeExtractor(payload), "", ai())

    [row] = service.review_page(db, client_id, statement).rows
    assert row.vendor == "Rick's Office Superstore"
    assert (row.expense_account, row.tax_code) == (expense, tax)
    assert row.auto_fields == {"vendor": True, "expense_account": True, "tax_code": True}
    assert "Expense account: vendor default" in row.match_note
    assert "Tax code: vendor default" in row.match_note


def test_vendor_defaults_fill_empties_but_keep_manual_on_refresh(db, client_id, tmp_path):
    from conftest import FakeExtractor

    lists = transactions.load_lists(db, client_id)
    expense, tax = lists.active_names("expense_account")[0], lists.active_tax_codes()[0]
    manual_expense = next(n for n in lists.active_names("expense_account") if n != expense)

    payload = {"transactions": [{"date": "2026-11-01", "description": "RICKS OFFICE SUPERSTORE 55", "amount": -10.0}]}
    [statement] = service.create_uploads(db, tmp_path / "up", 50 * 1024 * 1024, client_id, "Chequing", "R", [("a.pdf", pdf_bytes())])
    service.process(db, statement, FakeExtractor(payload), "", ai())
    [row] = service.review_page(db, client_id, statement).rows

    _set_vendor_defaults(db, client_id, "Rick's Office Superstore", expense, tax)
    form = {"txn_type": "expense", "txn_date": row.txn_date, "amount": row.amount, "description": row.description,
            "vendor": "Rick's Office Superstore", "expense_account": manual_expense, "tax_code": ""}
    service.update_transaction(db, client_id, statement, row.id, form, ai())

    [after] = service.review_page(db, client_id, statement).rows
    assert after.expense_account == manual_expense  # hand-set wins
    assert after.tax_code == tax  # empty filled from defaults
    assert after.auto_fields.get("tax_code") is True
    assert after.auto_fields.get("expense_account") is not True


def test_archived_vendor_default_is_not_usable(db, client_id):
    lists = transactions.load_lists(db, client_id)
    expense, tax = lists.active_names("expense_account")[0], lists.active_tax_codes()[0]
    _set_vendor_defaults(db, client_id, "Rick's Office Superstore", expense, tax)

    expense_item = next(i for i in qb_settings.items(db, client_id, "expense_accounts") if i.name == expense)
    qb_settings.set_active(db, client_id, expense_item.id, False)

    defaults = transactions.load_lists(db, client_id).vendor_defaults("Rick's Office Superstore")
    assert "expense_account" not in defaults
    assert defaults["tax_code"] == tax


def test_decision_client_reads_choice_and_refusal():
    def choice(request):
        import json

        body = json.loads(request.content)
        assert body["questions"]["match"]["type"] == "choice"
        assert set(body["questions"]["match"]["criteria"].values()) == {"Accounting Cycle", "No matching option"}
        return httpx.Response(200, json={"answers": {"match": {"type": "choice", "choice": "o1", "confidence": 0.93}}})

    client = DecisionClient("https://openrouter.ai/api/alpha/decisions", "k", "typesafe/jev-1.14", transport=httpx.MockTransport(choice))
    assert client.choose("state", "instructions", ["Accounting Cycle", "No matching option"]) == Choice("Accounting Cycle", 0.93)

    refused = DecisionClient("https://x/api/alpha/decisions", "k", "m",
                             transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"answers": {"match": {"type": "refusal"}}})))
    assert refused.choose("s", "i", ["A"]).name is None


def test_update_route_redraws_every_row(ai_client, fake_extractor):
    import re
    from test_statement_routes import import_lists, make_client, review_action, review_links, upload_statement

    fake_extractor.payload = {"transactions": [
        {"date": "2026-11-03", "description": "RICKS OFFICE SUPERSTORE 55", "amount": -10.0},
        {"date": "2026-11-04", "description": "RICKS OFFICE SUPERSTORE 77", "amount": -12.0},
    ]}
    client_id = make_client(ai_client, "Redraw")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT REDRAW")
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    first, second = re.findall(r'id="txn-(\d+)"', page)

    response = review_action(ai_client, client_id, statement, "recheck", rows=[{
        "id": int(first), "txn_type": "expense", "txn_date": "2026-11-03", "amount": "-10.00",
        "description": "RICKS OFFICE SUPERSTORE 55", "vendor": "Accounting Cycle",
        "expense_account": "", "tax_code": ""}])
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    html = payload["html"]
    assert 'id="txn-list"' in html and 'id="review-list-wrap"' in html
    other = html.split(f'id="txn-{second}"')[1]
    assert '<option value="Accounting Cycle" selected>' in other
    assert "learned" in other


def test_decision_client_reports_cost():
    def ok(request):
        return httpx.Response(200, json={
            "answers": {"match": {"type": "choice", "choice": "o1", "confidence": 0.9}},
            "usage": {"input_tokens": 400, "output_tokens": 0, "cost": 0.0000168},
        })

    client = DecisionClient("https://x/api/alpha/decisions", "k", "typesafe/jev-1.14", transport=httpx.MockTransport(ok))
    choice = client.choose("state", "pick one", ["A"])
    assert choice.cost_usd == pytest.approx(0.0000168)


def test_chat_matching_client_chooses_and_reports_cost():
    seen = {}

    def handler(request):
        import json

        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"choice": "Accounting Cycle", "confidence": 91}'}}],
            "usage": {"prompt_tokens": 2000, "completion_tokens": 500, "cost": 0.0042},
        })

    client = ChatMatchingClient("https://example.test/v1/", "secret", "vision-model", 3.0, 15.0,
                                transport=httpx.MockTransport(handler))
    choice = client.choose("Bank or card description: ZZTOP", "Which vendor?", ["Accounting Cycle", NO_MATCH_OPTION])
    assert choice == Choice("Accounting Cycle", 0.91, 0.0042)
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["body"]["model"] == "vision-model"
    assert seen["body"]["temperature"] == 0
    assert "ZZTOP" in seen["body"]["messages"][1]["content"]


def test_chat_matching_client_prices_when_provider_cost_missing():
    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"choice": "Accounting Cycle", "confidence": 88}'}}],
            "usage": {"prompt_tokens": 2000, "completion_tokens": 500},
        })

    client = ChatMatchingClient("https://example.test/v1", "k", "m", 3.0, 15.0, transport=httpx.MockTransport(handler))
    assert client.choose("state", "pick", ["Accounting Cycle"]).cost_usd == pytest.approx(0.0135)


@pytest.mark.parametrize(
    "content, expected",
    [
        ('{"choice": "none", "confidence": 99}', NO_MATCH_OPTION),
        ('{"choice": "Outside", "confidence": 99}', None),
        ('{"choice": "Accounting Cycle", "confidence": 101}', None),
        ('{"choice": "Accounting Cycle"}', None),
        ("not json", None),
    ],
)
def test_chat_matching_client_rejects_unclear_answers(content, expected):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = ChatMatchingClient("https://example.test/v1", "k", "m", transport=httpx.MockTransport(handler))
    choice = client.choose("state", "pick", ["Accounting Cycle", NO_MATCH_OPTION])
    assert choice.name == expected


def test_chat_matching_client_http_error_fails_closed():
    client = ChatMatchingClient("https://example.test/v1", "k", "m",
                                transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(AIServiceError, match="HTTP 500"):
        client.choose("state", "pick", ["Accounting Cycle"])


def test_chat_method_fills_through_matcher(db, client_id):
    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"choice": "Accounting Cycle", "confidence": 93}'}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 40, "cost": 0.001},
        })

    client = ChatMatchingClient("https://example.test/v1", "k", "vision-model", transport=httpx.MockTransport(handler))
    services = AIServices(decider=client, threshold=85.0, method="chat")
    found = Matcher(db, client_id, services).suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    assert (found.target, found.source, found.score) == ("Accounting Cycle", "ai", 93.0)


def test_chat_matching_client_rejects_non_text_content():
    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": [{"type": "text", "text": '{"choice": "Accounting Cycle", "confidence": 99}'}]}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001},
        })

    client = ChatMatchingClient("https://example.test/v1", "k", "m", transport=httpx.MockTransport(handler))
    choice = client.choose("state", "pick", ["Accounting Cycle"])
    assert choice.name is None and choice.cost_usd == pytest.approx(0.001)


class CountingDecider:
    model = "counting-decider"

    def __init__(self, name="Accounting Cycle", confidence=0.95):
        self.name = name
        self.confidence = confidence
        self.calls = 0

    def choose(self, state, instructions, options):
        self.calls += 1
        return Choice(self.name, self.confidence)


def test_ai_answer_is_cached(db, client_id):
    decider = CountingDecider()
    matcher = Matcher(db, client_id, ai(decider=decider))
    first = matcher.suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    second = matcher.suggest("vendor", "ZZTOP BILLING 99", VENDORS)  # same normalised description
    assert first.target == second.target == "Accounting Cycle"
    assert decider.calls == 1


def test_cache_key_changes_when_examples_change(db, client_id):
    decider = CountingDecider()
    matcher = Matcher(db, client_id, ai(decider=decider))
    matcher.suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    learn(db, client_id, "vendor", "OTHER MERCHANT 1", "Dan's Auto Emporium")
    matcher.suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    assert decider.calls == 2


def test_budget_exceeded_raises_before_network(db, client_id):
    import time

    from ibk.services.matching import AIBudgetExceeded

    decider = CountingDecider()
    matcher = Matcher(db, client_id, ai(decider=decider), deadline=time.monotonic() - 1)
    with pytest.raises(AIBudgetExceeded):
        matcher.suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    assert decider.calls == 0


def test_cached_answer_is_used_after_deadline(db, client_id):
    import time

    decider = CountingDecider()
    Matcher(db, client_id, ai(decider=decider)).suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    expired = Matcher(db, client_id, ai(decider=decider), deadline=time.monotonic() - 1)
    found = expired.suggest("vendor", "ZZTOP BILLING 7", VENDORS)
    assert found.target == "Accounting Cycle"
    assert decider.calls == 1


def test_matching_clients_default_to_ten_second_timeout():
    decision = DecisionClient("https://x/api/alpha/decisions", "k", "m")
    chat = ChatMatchingClient("https://example.test/v1", "k", "m")
    assert decision.client.timeout.read == 10.0
    assert chat.client.timeout.read == 10.0


# ---- Near-identical rows, refunds, and cheque details -------------------------


def _analyse(db, client_id, tmp_path, payload, reference="R"):
    from conftest import FakeExtractor

    [statement] = service.create_uploads(
        db, tmp_path / "up", 50 * 1024 * 1024, client_id, "Chequing", reference, [("a.pdf", pdf_bytes())]
    )
    document = {
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "transactions": payload,
    }
    service.process(db, statement, FakeExtractor(document), "", ai())
    return statement


def _save(db, client_id, statement, row, vendor="Rick's Office Superstore", expense="Supplies:Office"):
    form = {"txn_type": "expense", "txn_date": row.txn_date, "amount": row.amount, "description": row.description,
            "vendor": vendor, "expense_account": expense, "tax_code": ""}
    service.update_transaction(db, client_id, statement, row.id, form, ai())


def _rows(db, client_id, statement):
    return {row.id: row for row in service.review_page(db, client_id, statement).rows}


def test_learned_rule_matches_a_near_identical_description(db, client_id):
    learn(db, client_id, "vendor", "ZZTOP MACHINE 5Q33P6AG0 TORONTO ON", "Rick's Office Superstore")
    found = Matcher(db, client_id).suggest("vendor", "ZZTOP MACHINE 5R2LR2Y32 TORONTO ON", VENDORS)
    assert (found.target, found.source) == ("Rick's Office Superstore", "similar")
    assert 0 < found.score < 100


def test_learned_rule_needs_a_meaningful_prefix(db, client_id):
    learn(db, client_id, "vendor", "THE HOME DEPOT 7234", "Rick's Office Superstore")
    assert Matcher(db, client_id).suggest("vendor", "THE HOME HARDWARE 12", VENDORS) is None


def test_generic_banking_words_are_not_learned(db, client_id):
    learn(db, client_id, "vendor", "CHQ 2211", "Rick's Office Superstore")
    assert db.execute("SELECT COUNT(*) FROM match_rules").fetchone()[0] == 0
    assert Matcher(db, client_id).suggest("vendor", "CHQ 2212", VENDORS) is None


def test_archived_target_does_not_hide_another_rule(db, client_id):
    learn(db, client_id, "vendor", "ZZTOP MACHINE 5Q33P6AG0 TORONTO ON", "Accounting Cycle")
    learn(db, client_id, "vendor", "ZZTOP MACHINE", "Rick's Office Superstore")
    found = Matcher(db, client_id).suggest(
        "vendor", "ZZTOP MACHINE 5Q33P6AG0 TORONTO ON", ["Rick's Office Superstore"]
    )
    assert found.target == "Rick's Office Superstore"


def test_refresh_applies_a_saved_match_to_a_near_identical_row(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "ZZTOP MACHINE 5Q33P6AG0 TORONTO ON", "amount": -10.0},
        {"date": "2026-11-02", "description": "ZZTOP MACHINE 5R2LR2Y32 TORONTO ON", "amount": -12.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    _save(db, client_id, statement, first)
    after = _rows(db, client_id, statement)
    assert after[second.id].vendor == "Rick's Office Superstore"
    assert "similar description" in after[second.id].match_note


def test_refresh_turns_a_taught_refund_into_an_expense(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "SUPERSTORE CREDIT 101", "amount": 50.0},
        {"date": "2026-11-02", "description": "SUPERSTORE CREDIT 102", "amount": 77.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    assert second.txn_type == "customer_payment"
    _save(db, client_id, statement, first)
    after = _rows(db, client_id, statement)
    assert after[second.id].txn_type == "expense"
    assert after[second.id].vendor == "Rick's Office Superstore"
    assert "Refund" in " ".join(after[second.id].flags)


def test_refresh_keeps_a_customer_payment_when_the_customer_matches(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "E-TRANSFER KITCHENER BLADES 77", "amount": 300.0},
    ])
    learn(db, client_id, "vendor", "E-TRANSFER KITCHENER BLADES 77", "Rick's Office Superstore")
    learn(db, client_id, "expense_account", "E-TRANSFER KITCHENER BLADES 77", "Supplies:Office")
    service.refresh_suggestions(db, client_id, statement, ai=None)
    [row] = service.review_page(db, client_id, statement).rows
    assert row.txn_type == "customer_payment"
    assert row.customer == "Kitchener Blades"


def test_cheque_notes_are_used_for_matching(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "CHQ #2211", "amount": -50.0,
         "cheque_number": "2211", "notes": "Rick's Office Superstore"},
    ])
    [row] = service.review_page(db, client_id, statement).rows
    assert row.vendor == "Rick's Office Superstore"
    assert "name in description" in row.match_note


def test_a_cheque_number_reuses_confirmed_fields(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "CHQ #3300", "amount": -50.0, "cheque_number": "3300"},
        {"date": "2026-11-02", "description": "CHEQUE CLEARING 3300", "amount": -50.0, "cheque_number": "3300"},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    _save(db, client_id, statement, first)
    after = _rows(db, client_id, statement)
    assert after[second.id].vendor == "Rick's Office Superstore"
    assert "same cheque number" in after[second.id].match_note


def test_a_cheque_number_reuses_fields_across_statements(db, client_id, tmp_path):
    first_statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-10-01", "description": "CHQ #4400", "amount": -50.0, "cheque_number": "4400"},
    ], reference="One")
    second_statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "CHEQUE 4400 CLEARED", "amount": -50.0, "cheque_number": "4400"},
    ], reference="Two")
    [first] = service.review_page(db, client_id, first_statement).rows
    _save(db, client_id, first_statement, first)
    service.refresh_suggestions(db, client_id, second_statement, ai=None)
    [second] = service.review_page(db, client_id, second_statement).rows
    assert second.vendor == "Rick's Office Superstore"


# ---- Learned transaction types ------------------------------------------------


def _save_as(db, client_id, statement, row, txn_type, **fields):
    form = {"txn_type": txn_type, "txn_date": row.txn_date, "amount": row.amount, "description": row.description}
    form.update(fields)
    service.update_transaction(db, client_id, statement, row.id, form, ai())


def test_a_changed_type_is_reused_when_the_statement_is_analysed_again(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "E-TRANSFER KITCHENER BLADES 77", "amount": 300.0},
    ])
    [first] = service.review_page(db, client_id, statement).rows
    assert first.txn_type == "customer_payment"
    _save_as(db, client_id, statement, first, "expense",
             vendor="Rick's Office Superstore", expense_account="Supplies:Office")

    later = _analyse(db, client_id, tmp_path, [
        {"date": "2026-12-01", "description": "E-TRANSFER KITCHENER BLADES 88", "amount": 300.0},
    ])
    [second] = service.review_page(db, client_id, later).rows
    assert second.txn_type == "expense"
    assert second.vendor == "Rick's Office Superstore"


def test_a_changed_type_is_reused_on_a_deposit_row(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "DEPOSIT CASH 77", "amount": 40.0},
        {"date": "2026-12-01", "description": "DEPOSIT CASH 88", "amount": 40.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    assert first.txn_type == second.txn_type == "deposit"
    _save_as(db, client_id, statement, first, "expense",
             vendor="Rick's Office Superstore", expense_account="Supplies:Office")
    after = _rows(db, client_id, statement)
    assert after[second.id].txn_type == "expense"
    assert after[second.id].vendor == "Rick's Office Superstore"


def test_a_changed_type_is_reused_on_a_transfer_row(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "PAYMENT THANK YOU 9981", "amount": -500.0},
        {"date": "2026-12-01", "description": "PAYMENT THANK YOU 9982", "amount": -500.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    assert first.txn_type == second.txn_type == "transfer"
    _save_as(db, client_id, statement, first, "expense")
    after = _rows(db, client_id, statement)
    assert after[second.id].txn_type == "expense"


def test_a_changed_type_to_customer_payment_is_reused(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "STORE REFUND 101", "amount": 50.0},
        {"date": "2026-12-01", "description": "STORE REFUND 102", "amount": 50.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    assert first.txn_type == second.txn_type == "expense"
    _save_as(db, client_id, statement, first, "customer_payment", customer="Kitchener Blades")
    after = _rows(db, client_id, statement)
    assert after[second.id].txn_type == "customer_payment"
    assert after[second.id].customer == "Kitchener Blades"


def test_a_changed_type_to_transfer_is_reused(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "ZZTOP MACHINE 555", "amount": -20.0},
        {"date": "2026-12-01", "description": "ZZTOP MACHINE 666", "amount": -20.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    assert first.txn_type == second.txn_type == "expense"
    _save_as(db, client_id, statement, first, "transfer", transfer_account="Credit Cards:Visa")
    after = _rows(db, client_id, statement)
    assert after[second.id].txn_type == "transfer"
    assert after[second.id].direction == "sending"


def test_a_type_saved_by_hand_is_not_overridden_by_a_rule(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "MANUAL CHECK 1", "amount": -10.0},
        {"date": "2026-12-01", "description": "MANUAL CHECK 2", "amount": -10.0},
    ])
    first, second = service.review_page(db, client_id, statement).rows
    _save_as(db, client_id, statement, second, "deposit")
    _save_as(db, client_id, statement, first, "expense",
             vendor="Rick's Office Superstore", expense_account="Supplies:Office")
    after = _rows(db, client_id, statement)
    assert after[second.id].txn_type == "deposit"


def test_a_learned_type_is_skipped_when_the_sign_does_not_fit(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "KITCHENER BLADES 77", "amount": 100.0},
    ])
    [first] = service.review_page(db, client_id, statement).rows
    _save_as(db, client_id, statement, first, "customer_payment", customer="Kitchener Blades")

    later = _analyse(db, client_id, tmp_path, [
        {"date": "2026-12-01", "description": "KITCHENER BLADES 88", "amount": -100.0},
    ])
    [second] = service.review_page(db, client_id, later).rows
    assert second.txn_type == "expense"


def test_field_history_decides_the_type_of_a_deposit_row(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "DEPOSIT ZZTOP MACHINE 77", "amount": 40.0},
    ])
    [row] = service.review_page(db, client_id, statement).rows
    assert row.txn_type == "deposit"
    learn(db, client_id, "vendor", "DEPOSIT ZZTOP MACHINE 77", "Rick's Office Superstore")
    learn(db, client_id, "expense_account", "DEPOSIT ZZTOP MACHINE 77", "Supplies:Office")
    service.refresh_suggestions(db, client_id, statement, ai=None)
    [after] = service.review_page(db, client_id, statement).rows
    assert after.txn_type == "expense"
    assert after.vendor == "Rick's Office Superstore"


def test_field_history_decides_the_type_of_an_expense_row(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "STORE REFUND 101", "amount": 50.0},
    ])
    [row] = service.review_page(db, client_id, statement).rows
    assert row.txn_type == "expense"
    learn(db, client_id, "customer", "STORE REFUND 101", "Kitchener Blades")
    service.refresh_suggestions(db, client_id, statement, ai=None)
    [after] = service.review_page(db, client_id, statement).rows
    assert after.txn_type == "customer_payment"
    assert after.customer == "Kitchener Blades"


def test_the_same_cheque_number_decides_the_type_across_statements(db, client_id, tmp_path):
    transfer_statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "PAYMENT THANK YOU 5500", "amount": -50.0, "cheque_number": "5500"},
    ], reference="Two")
    [transfer] = service.review_page(db, client_id, transfer_statement).rows
    assert transfer.txn_type == "transfer"

    cheque_statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-10-01", "description": "CHQ #5500", "amount": -50.0, "cheque_number": "5500"},
    ], reference="One")
    [cheque] = service.review_page(db, client_id, cheque_statement).rows
    _save_as(db, client_id, cheque_statement, cheque, "expense",
             vendor="Rick's Office Superstore", expense_account="Supplies:Office")

    service.refresh_suggestions(db, client_id, transfer_statement, ai=None)
    [after] = service.review_page(db, client_id, transfer_statement).rows
    assert after.txn_type == "expense"
    assert after.vendor == "Rick's Office Superstore"


def test_a_type_saved_by_hand_is_not_overridden_by_field_history(db, client_id, tmp_path):
    statement = _analyse(db, client_id, tmp_path, [
        {"date": "2026-11-01", "description": "ZZTOP MACHINE 1", "amount": -10.0},
    ])
    [row] = service.review_page(db, client_id, statement).rows
    _save_as(db, client_id, statement, row, "deposit")
    db.execute("DELETE FROM match_type_rules")
    db.commit()
    learn(db, client_id, "vendor", "ZZTOP MACHINE 1", "Rick's Office Superstore")
    learn(db, client_id, "expense_account", "ZZTOP MACHINE 1", "Supplies:Office")
    service.refresh_suggestions(db, client_id, statement, ai=None)
    [after] = service.review_page(db, client_id, statement).rows
    assert after.txn_type == "deposit"


def test_learned_type_matches_a_near_identical_description(db, client_id):
    learn_type(db, client_id, "ZZTOP MACHINE 5Q33P6AG0 TORONTO ON", "transfer")
    assert Matcher(db, client_id).learned_type("ZZTOP MACHINE 5R2LR2Y32 TORONTO ON") == "transfer"
    assert Matcher(db, client_id).learned_type("SOMETHING ELSE") is None


def test_a_short_generic_type_pattern_is_not_learned(db, client_id):
    learn_type(db, client_id, "CHQ 2211", "transfer")
    assert db.execute("SELECT COUNT(*) FROM match_type_rules").fetchone()[0] == 0
    learn_type(db, client_id, "PAYMENT THANK YOU 1", "expense")
    assert db.execute("SELECT COUNT(*) FROM match_type_rules").fetchone()[0] == 1
