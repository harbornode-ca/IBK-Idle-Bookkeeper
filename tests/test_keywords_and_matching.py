import pytest

from ibk.services import keywords, transactions
from ibk.services.clients import create_client
from ibk.services.keywords import KeywordError
from ibk.services.matching import Matcher, learn, normalize


def test_normalize_folds_accents_before_dropping_characters():
    assert normalize("Ministère du Revenu") == "MINISTERE DU REVENU"


def test_normalize_drops_digits_punctuation_and_apostrophes():
    assert normalize("POS Dan's #55 Auto") == "POS DANS AUTO"
    assert normalize("") == ""


def test_new_clients_get_default_keywords(db):
    client = create_client(db, "Sample")
    assert "PAYMENT" in keywords.keyword_texts(db, client.id, "payment")
    assert "RETURN" in keywords.keyword_texts(db, client.id, "return")
    assert "DEPOSIT" in keywords.keyword_texts(db, client.id, "deposit")


def test_keyword_add_and_delete_are_per_client(db):
    first = create_client(db, "First").id
    second = create_client(db, "Second").id
    keywords.add_keyword(db, first, "payment", "  autopay  ")
    assert "AUTOPAY" in keywords.keyword_texts(db, first, "payment")
    assert "AUTOPAY" not in keywords.keyword_texts(db, second, "payment")
    with pytest.raises(KeywordError, match="already"):
        keywords.add_keyword(db, first, "payment", "AUTOPAY")
    keyword_id = [i for i, word in keywords.keywords(db, first, "payment") if word == "AUTOPAY"][0]
    keywords.delete_keyword(db, first, keyword_id)
    assert "AUTOPAY" not in keywords.keyword_texts(db, first, "payment")


def test_keyword_validation(db):
    client = create_client(db, "Sample").id
    with pytest.raises(KeywordError, match="Enter a keyword"):
        keywords.add_keyword(db, client, "payment", "   ")
    with pytest.raises(KeywordError, match="Unknown"):
        keywords.add_keyword(db, client, "other", "X")


def test_learned_pattern_beats_name_and_only_active_targets_count(db):
    client = create_client(db, "Sample").id
    learn(db, client, "vendor", "POS RICKS OFFICE SUPERSTORE 55", "Rick's Office Superstore")
    found = Matcher(db, client).suggest("vendor", "POS RICKS OFFICE SUPERSTORE 99", ["Rick's Office Superstore"])
    assert (found.target, found.source) == ("Rick's Office Superstore", "learned")
    assert Matcher(db, client).suggest("vendor", "POS RICKS OFFICE SUPERSTORE 99", []) is None


def test_name_match_requires_minimum_length(db):
    client = create_client(db, "Sample").id
    assert Matcher(db, client).suggest("vendor", "ABC PURCHASE", ["ABC"]) is None
    found = Matcher(db, client).suggest("vendor", "PURCHASE AT ACME SUPPLY", ["Acme Supply"])
    assert (found.target, found.source) == ("Acme Supply", "name")


def test_classification_rules_by_account_kind():
    lists = {"payment": ["PAYMENT"], "return": ["REFUND"], "deposit": ["DEPOSIT"]}
    cases = [
        ("bank", -100, "RENT", "expense", ""),
        ("bank", 100, "CLIENT PAYMENT", "customer_payment", ""),
        ("bank", 500, "PAYMENT RECEIVED", "customer_payment", ""),
        ("bank", 100, "DEPOSIT CASH", "deposit", ""),
        ("bank", -500, "PAYMENT THANK YOU", "transfer", "sending"),
        ("credit", 45, "COFFEE", "expense", ""),
        ("credit", -200, "PAYMENT THANK YOU", "transfer", "receiving"),
    ]
    for account_kind, amount, description, txn_type, direction in cases:
        result = transactions.classify(account_kind, amount, description, lists)
        assert (result.txn_type, result.direction) == (txn_type, direction), description


def test_refund_hints_classify_as_expense_refunds():
    lists = {"payment": [], "return": ["REFUND"], "deposit": []}
    refund = transactions.classify("bank", 80, "STORE REFUND", lists)
    assert refund.txn_type == "expense" and refund.flags == []
    credit = transactions.classify("credit", -30, "STORE CREDIT", lists)
    assert credit.txn_type == "expense" and credit.flags == []
    review = transactions.classify("bank", -80, "STORE REFUND", lists)
    assert review.txn_type == "expense" and "Check" in review.flags[0]


def test_match_text_includes_cheque_details():
    assert transactions.match_text("CHQ 2211", "Hydro One", "2211") == "CHQ 2211 Hydro One CHEQUE 2211"
    assert transactions.match_text("POS STORE 55") == "POS STORE 55"
