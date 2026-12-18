import sqlite3

import pytest

from ibk.services.transactions import Lists, row_problems, sign_problem


def lists_for(*entries):
    """entries: (kind, name, active, imported, detail)"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE qb_list_items (kind TEXT, name TEXT, active INTEGER, detail TEXT, source_import_id INTEGER)"
    )
    for kind, name, active, imported, detail in entries:
        conn.execute(
            "INSERT INTO qb_list_items VALUES (?, ?, ?, ?, ?)",
            (kind, name, int(active), __import__("json").dumps(detail), 1 if imported else None),
        )
    return Lists(conn.execute("SELECT * FROM qb_list_items").fetchall())


def expense_row(**overrides):
    row = {
        "txn_date": "2026-11-03", "txn_type": "expense", "direction": "", "amount_cents": 12000,
        "vendor": "Rick's", "customer": "", "expense_account": "Supplies:Office",
        "payment_method": "Visa", "tax_code": "", "transfer_account": "",
    }
    row.update(overrides)
    return row


GOOD = lists_for(
    ("vendor", "Rick's", True, True, {}),
    ("expense_account", "Supplies:Office", True, True, {}),
    ("expense_account", "PST Expenses", True, True, {}),
    ("payment_method", "Visa", True, True, {}),
    ("tax_rate", "GST On Purchase 5.0%", True, True, {"rate": "5.0", "side": "Purchase", "account": "GST/HST Payable"}),
    ("tax_rate", "GST On Purchase 0.0%", True, True, {"rate": "0.0", "side": "Purchase", "account": "GST/HST Payable"}),
    ("tax_rate", "PST On Purchase 8.0%", True, True, {"rate": "8.0", "side": "Purchase", "account": ""}),
    ("tax_rate", "PST On Purchase 0.0%", True, True, {"rate": "0.0", "side": "Purchase", "account": ""}),
    ("tax_code", "G", True, True, {"description": "GST Only", "taxable": "Y"}),
    ("tax_code", "P", True, True, {"description": "PST Only", "taxable": "Y"}),
    ("tax_code", "S", True, True, {"description": "Standard", "taxable": "Y"}),
    ("tax_code", "Z", True, True, {"description": "Zero Rated", "taxable": "Y"}),
    ("tax_code", "E", True, True, {"description": "Tax Exempt", "taxable": "N"}),
    ("credit_account", "Visa", True, True, {}),
    ("bank_account", "Chequing", True, True, {}),
)


def test_sign_rules():
    assert sign_problem("bank", "expense", "", -100) is None
    assert sign_problem("bank", "expense", "", 100) is None  # a refund
    assert sign_problem("credit", "expense", "", 100) is None
    assert sign_problem("credit", "expense", "", -100) is None  # a refund
    assert sign_problem("bank", "expense", "", 0) == "Amount cannot be zero."
    assert "must be positive" in sign_problem("bank", "customer_payment", "", -100)
    assert "must be negative" in sign_problem("credit", "transfer", "receiving", 100)
    assert "sending must be negative" in sign_problem("bank", "transfer", "sending", 100)
    assert "receiving must be positive" in sign_problem("bank", "transfer", "receiving", -100)
    assert "Choose whether" in sign_problem("bank", "transfer", "", -100)
    assert "Amount is missing" in sign_problem("bank", "expense", "", None)


def test_is_refund_is_the_reverse_sign_of_an_expense():
    from ibk.services.transactions import is_refund

    assert is_refund("bank", "expense", 100) is True
    assert is_refund("bank", "expense", -100) is False
    assert is_refund("credit", "expense", -100) is True
    assert is_refund("credit", "expense", 100) is False
    assert is_refund("bank", "customer_payment", 100) is False
    assert is_refund("bank", "expense", None) is False


def test_complete_expense_has_no_problems():
    assert row_problems(expense_row(), "credit", "Visa", GOOD, for_export=True) == []


def test_missing_fields_are_reported():
    problems = row_problems(expense_row(vendor="", txn_date="", amount_cents=-12000), "bank", "Chequing", GOOD, for_export=False)
    assert "Vendor is required." in problems
    assert "Date is missing or invalid." in problems


def test_archived_and_unknown_values_are_reported():
    archived = lists_for(("vendor", "Rick's", False, True, {}), ("expense_account", "Supplies:Office", True, True, {}), ("payment_method", "Visa", True, True, {}))
    problems = row_problems(expense_row(), "credit", "Visa", archived, for_export=False)
    assert any("archived" in p for p in problems)
    problems = row_problems(expense_row(expense_account="Nope"), "credit", "Visa", GOOD, for_export=False)
    assert any("not in the lists" in p for p in problems)


def test_export_requires_imported_expense_account():
    manual = lists_for(
        ("vendor", "Rick's", True, False, {}),
        ("expense_account", "Supplies:Office", True, False, {}),
        ("payment_method", "Visa", True, True, {}),
    )
    problems = row_problems(expense_row(), "credit", "Visa", manual, for_export=True)
    assert any("must be imported from QuickBooks" in p for p in problems)
    assert row_problems(expense_row(), "credit", "Visa", manual, for_export=False) == []


def test_tax_code_percent_resolves_confirmed_code_meanings():
    assert GOOD.tax_code_percent("G") == "5"
    assert GOOD.tax_code_percent("P") == "8"
    assert GOOD.tax_code_percent("S") == "13"
    assert GOOD.tax_code_percent("Z") == "0"
    assert GOOD.tax_code_percent("E") == "0"
    assert GOOD.tax_code_percent("X") is None
    assert GOOD.active_tax_codes() == ["E", "G", "P", "S", "Z"]


def test_tax_code_must_be_active():
    assert row_problems(expense_row(tax_code="G"), "credit", "Visa", GOOD, for_export=True) == []
    unknown = expense_row(tax_code="X")
    assert any("not an active tax code" in p for p in row_problems(unknown, "credit", "Visa", GOOD, for_export=True))


def test_pst_and_standard_codes_are_exportable_without_tax_account():
    # PST components have no ACCNT in QuickBooks; IBK splits their portion to
    # the PST Expenses account (present in GOOD), GST to its own account.
    for code in ("P", "S", "Z", "E"):
        assert row_problems(expense_row(tax_code=code), "credit", "Visa", GOOD, for_export=True) == [], code


def test_coded_purchases_need_no_separate_tax_account():
    # QuickBooks calculates the tax from the code, so no tax account is needed for export.
    lists = lists_for(
        ("vendor", "Rick's", True, True, {}),
        ("expense_account", "Supplies:Office", True, True, {}),
        ("payment_method", "Visa", True, True, {}),
        ("tax_rate", "GST On Purchase 5.0%", True, True, {"rate": "5.0", "side": "Purchase", "account": "GST/HST Payable"}),
        ("tax_rate", "PST On Purchase 8.0%", True, True, {"rate": "8.0", "side": "Purchase", "account": ""}),
        ("tax_code", "G", True, True, {"description": "GST Only", "taxable": "Y"}),
        ("tax_code", "P", True, True, {"description": "PST Only", "taxable": "Y"}),
        ("tax_code", "S", True, True, {"description": "Standard", "taxable": "Y"}),
    )
    for code in ("G", "P", "S"):
        assert row_problems(expense_row(tax_code=code), "credit", "Visa", lists, for_export=True) == [], code


def test_pretax_amount_for_coded_totals():
    assert GOOD.tax_code_net_cents("P", 4009) == 3712
    assert GOOD.tax_code_net_cents("S", 11300) == 10000
    assert GOOD.tax_code_net_cents("G", 3180) == 3029
    assert GOOD.tax_code_net_cents("X", 3180) is None


def test_explicit_tax_lines_post_pst_to_pst_payable():
    assert GOOD.tax_code_tax_splits("P", 10800) == [("PST Payable", 800, "PST On Purchase 8.0%")]
    assert GOOD.tax_code_tax_splits("S", 11300) == [
        ("GST/HST Payable", 500, "GST On Purchase 5.0%"),
        ("PST Payable", 800, "PST On Purchase 8.0%"),
    ]
    assert GOOD.tax_code_tax_splits("Z", 10000) == []
    assert GOOD.tax_code_tax_splits("E", 10000) == []


def test_tax_code_must_be_imported_and_resolvable_for_export():
    lists = lists_for(
        ("vendor", "Rick's", True, True, {}),
        ("expense_account", "Supplies:Office", True, True, {}),
        ("payment_method", "Visa", True, True, {}),
        ("tax_rate", "GST On Purchase 5.0%", True, True, {"rate": "5.0", "side": "Purchase", "account": "GST/HST Payable"}),
        ("tax_code", "H", True, False, {"description": "GST Only", "taxable": "Y"}),
        ("tax_code", "Q", True, True, {"description": "Mystery", "taxable": "Y"}),
    )
    manual = row_problems(expense_row(tax_code="H"), "credit", "Visa", lists, for_export=True)
    assert any("must be imported from QuickBooks" in p for p in manual)
    assert row_problems(expense_row(tax_code="H"), "credit", "Visa", lists, for_export=False) == []
    unknown = row_problems(expense_row(tax_code="Q"), "credit", "Visa", lists, for_export=True)
    assert any("no known purchase tax rate" in p for p in unknown)
    assert row_problems(expense_row(tax_code="Q"), "credit", "Visa", lists, for_export=False) == []


def test_hst_code_uses_hst_purchase_rate_for_subtotal():
    lists = lists_for(
        ("vendor", "Rick's", True, True, {}),
        ("expense_account", "Supplies:Office", True, True, {}),
        ("payment_method", "Visa", True, True, {}),
        ("tax_rate", "HST On Purchase 13.0%", True, True, {"rate": "13.0", "side": "Purchase", "account": "GST/HST Payable"}),
        ("tax_code", "H", True, True, {"description": "HST Only", "taxable": "Y"}),
    )
    assert lists.tax_code_percent("H") == "13"
    assert lists.tax_code_net_cents("H", 11300) == 10000
    assert row_problems(expense_row(tax_code="H"), "credit", "Visa", lists, for_export=True) == []


def test_gst_itc_item_resolves_g_code():
    lists = lists_for(
        ("tax_rate", "GST (ITC)", True, True, {"rate": "5.0", "side": "Purchase", "account": "GST/HST Payable"}),
        ("tax_code", "G", True, True, {"description": "GST Only", "taxable": "Y"}),
    )
    assert lists.tax_code_percent("G") == "5"
    assert lists.tax_code_net_cents("G", 10500) == 10000


def test_stax_group_mapping_calculates_combined_rate():
    lists = lists_for(
        ("tax_rate", "GST (ITC)", True, True, {"rate": "5.0", "side": "Purchase", "account": "GST/HST Payable"}),
        ("tax_rate", "PST (ON) on purchases", True, True, {"rate": "8.0", "side": "Purchase", "account": ""}),
        ("tax_rate", "Standard ON Purchases", True, True, {
            "rate": "13.0", "side": "Purchase",
            "members": ["GST (ITC)", "PST (ON) on purchases"], "account": "",
        }),
        ("tax_code", "S", True, True, {
            "description": "Standard Taxes (GST/PST)", "taxable": "Y",
            "purchase_tax_item": "Standard ON Purchases",
        }),
    )
    assert lists.tax_code_percent("S") == "13"
    assert lists.tax_code_net_cents("S", 11300) == 10000
    assert lists.tax_code_tax_splits("S", 11300) == [
        ("GST/HST Payable", 500, "GST (ITC)"),
        ("PST Payable", 800, "PST (ON) on purchases"),
    ]


def test_mapped_purchase_item_is_named_in_problem():
    lists = lists_for(
        ("vendor", "Rick's", True, True, {}),
        ("expense_account", "Supplies:Office", True, True, {}),
        ("payment_method", "Visa", True, True, {}),
        ("tax_code", "G", True, True, {
            "description": "GST Only", "taxable": "Y", "purchase_tax_item": "GST (ITC)",
        }),
    )
    problems = row_problems(expense_row(tax_code="G"), "credit", "Visa", lists, for_export=True)
    assert problems == ["Tax code “G” has no purchase tax item “GST (ITC)” in the tax rate list."]


def test_missing_purchase_item_is_named_in_problem():
    lists = lists_for(
        ("vendor", "Rick's", True, True, {}),
        ("expense_account", "Supplies:Office", True, True, {}),
        ("payment_method", "Visa", True, True, {}),
        ("tax_rate", "GST On Purchase 5.0%", False, True, {"rate": "5.0", "side": "Purchase", "account": "GST/HST Payable"}),
        ("tax_code", "G", True, True, {"description": "GST Only", "taxable": "Y"}),
    )
    problems = row_problems(expense_row(tax_code="G"), "credit", "Visa", lists, for_export=True)
    assert problems == [
        "Tax code “G” has no known purchase tax rate (no active GST purchase tax item above 0% in the tax rate list)."
    ]


@pytest.mark.parametrize(
    "row, account, message",
    [
        ({"txn_type": "customer_payment", "customer": "", "amount_cents": 1000, "direction": ""}, "bank", "Customer is required."),
        ({"txn_type": "transfer", "transfer_account": "", "amount_cents": -100, "direction": "sending"}, "bank", "Transfer account is required."),
        ({"txn_type": "transfer", "transfer_account": "Chequing", "amount_cents": -100, "direction": "sending"}, "bank", "must be different"),
    ],
)
def test_other_types_required_fields(row, account, message):
    base = {"txn_date": "2026-11-03", "vendor": "", "expense_account": "", "payment_method": "", "tax_code": "", "customer": "", "transfer_account": ""}
    base.update(row)
    assert message in " ".join(row_problems(base, account, "Chequing", GOOD, for_export=False))


def test_credit_card_rejects_customer_payments():
    row = {"txn_date": "2026-11-03", "txn_type": "customer_payment", "direction": "", "amount_cents": 100,
           "vendor": "", "customer": "", "expense_account": "", "payment_method": "", "tax_code": "", "transfer_account": ""}
    assert any("not allowed" in p for p in row_problems(row, "credit", "Visa", GOOD, for_export=False))
