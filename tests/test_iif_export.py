from ibk.services import iif_export
from ibk.services.iif_export import ExportLine

CODED_SPL = "!SPL\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\tSALESTAXCODE\n"
PLAIN_SPL = "!SPL\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\n"


def expense(**overrides):
    values = dict(
        txn_type="expense", txn_date="2026-11-03", account="Visa", account_kind="credit", amount_cents=-12000,
        description="Rick's supplies", cheque_number="", vendor="Rick's Office Superstore",
        expense_account="Supplies:Office", tax_code="G", net_cents=11429,
    )
    values.update(overrides)
    return ExportLine(**values)


def build(lines):
    return iif_export.build(lines, "YYYY-MM-DD", [], [], "2026-12-13")


def rows(text, prefix):
    return [l.split("\t") for l in text.splitlines() if l.startswith(prefix)]


def plain_block(text):
    return text.split(PLAIN_SPL)[1] if PLAIN_SPL in text else ""


def assert_plain_balanced(text):
    """Every transaction in the plain block balances to zero."""
    group, groups = [], []
    for line in plain_block(text).splitlines():
        if line == "ENDTRNS":
            groups.append(group)
            group = []
        elif line.startswith(("TRNS\t", "SPL\t")):
            group.append(line.split("\t"))
    for g in groups:
        assert round(sum(float(f[5]) for f in g), 2) == 0, g


def test_card_charge_is_one_coded_transaction_with_pretax_split():
    text = build([expense()])
    assert CODED_SPL in text and PLAIN_SPL not in text
    charge = rows(text, "TRNS\tCREDIT CARD\t")[0]
    assert charge[3:6] == ["Visa", "Rick's Office Superstore", "-120.00"]
    split = rows(text, "SPL\tCREDIT CARD\t")[0]
    assert split[3:6] == ["Supplies:Office", "", "114.29"] and split[7] == "G"
    assert "BILL" not in text and "Accounts Payable" not in text and "GST/HST Payable" not in text


def test_uncoded_charge_goes_in_plain_block_with_full_amount():
    text = build([expense(tax_code="", net_cents=None)])
    split = rows(text, "SPL\tCREDIT CARD\t")[0]
    assert split[5] == "120.00" and len(split) == 7
    assert_plain_balanced(text)


def test_bank_charge_is_cheque_with_code():
    line = expense(account="Chequing", account_kind="bank", amount_cents=-3180,
                   vendor="Children's Charities", expense_account="Payroll Expenses", tax_code="G", net_cents=3029)
    text = build([line])
    assert "TRNS\tCHEQUE\t2026-11-03\tChequing\tChildren's Charities\t-31.80" in text
    assert "SPL\tCHEQUE\t2026-11-03\tPayroll Expenses\t\t30.29" in text and text.count("\tG\n") >= 1


def test_standard_and_pst_codes_send_pretax_amount_with_code():
    text = build([expense(amount_cents=-11300, tax_code="S", net_cents=10000)])
    split = rows(text, "SPL\tCREDIT CARD\t")[0]
    assert split[5] == "100.00" and split[7] == "S"


def test_zero_rated_and_exempt_codes_send_full_amount_with_code():
    text = build([expense(tax_code="Z", net_cents=12000), expense(tax_code="E", net_cents=12000)])
    splits = rows(text, "SPL\tCREDIT CARD\t")
    assert [s[5] for s in splits] == ["120.00", "120.00"] and [s[7] for s in splits] == ["Z", "E"]


def test_card_refund_is_ccard_refund_with_coded_reversing_split():
    line = expense(refund=True, amount_cents=-12000, tax_code="P", net_cents=11100)
    text = build([line])
    charge = rows(text, "TRNS\tCCARD REFUND\t")[0]
    assert charge[3:6] == ["Visa", "Rick's Office Superstore", "120.00"]
    split = rows(text, "SPL\tCCARD REFUND\t")[0]
    assert split[5] == "-111.00" and split[7] == "P"


def test_bank_refund_is_deposit_with_explicit_tax_lines_and_no_code():
    line = expense(refund=True, account="Chequing", account_kind="bank", amount_cents=3180,
                   vendor="Children's Charities", expense_account="Payroll Expenses", tax_code="",
                   net_cents=3029, tax_splits=[("GST/HST Payable", 151, "GST On Purchase 5.0%")])
    text = build([line])
    assert "TRNS\tDEPOSIT\t2026-11-03\tChequing\tChildren's Charities\t31.80" in text
    assert "SPL\tDEPOSIT\t2026-11-03\tPayroll Expenses\t\t-30.29" in text
    assert "SPL\tDEPOSIT\t2026-11-03\tGST/HST Payable\t\t-1.51\tGST On Purchase 5.0%" in text
    assert_plain_balanced(text)


def test_bank_refund_with_pst_writes_pst_to_pst_payable():
    line = expense(refund=True, account="Chequing", account_kind="bank", amount_cents=4009,
                   vendor="Accounting Cycle", expense_account="Bank Fees", tax_code="P", net_cents=3712,
                   tax_splits=[("PST Payable", 297, "PST On Purchase 8.0%")])
    text = build([line])
    assert "SPL\tDEPOSIT\t2026-11-03\tBank Fees\t\t-37.12" in text
    assert "SPL\tDEPOSIT\t2026-11-03\tPST Payable\t\t-2.97\tPST On Purchase 8.0%" in text
    assert_plain_balanced(text)


def test_transfer_and_payment_are_plain_and_balance():
    sending = ExportLine(txn_type="transfer", txn_date="2026-11-08", account="Chequing", amount_cents=-50000,
                         description="Card payment", cheque_number="", transfer_account="Credit Cards:Visa", direction="sending")
    payment = ExportLine(txn_type="customer_payment", txn_date="2026-11-05", account="Chequing", amount_cents=30000,
                         description="E-transfer", cheque_number="", customer="Kitchener Blades")
    text = build([sending, payment])
    assert PLAIN_SPL in text and "TRANSFER" in text and "PAYMENT" in text
    assert_plain_balanced(text)


def test_coded_and_plain_blocks_each_get_their_header():
    text = build([expense(), expense(tax_code="", net_cents=None, vendor="Other", amount_cents=-500)])
    assert CODED_SPL in text and PLAIN_SPL in text
    assert text.index(CODED_SPL) < text.index(PLAIN_SPL)


def test_no_tax_column_on_bills_or_card_splits_without_code():
    text = build([expense(tax_code="", net_cents=None)])
    assert "TAXCODE" not in text and "BILL" not in text


def test_new_lists_are_written_first():
    text = iif_export.build([expense()], "YYYY-MM-DD", ["Acme"], ["Bentley"], "x")
    assert text.index("!VEND") < text.index("!CUST") < text.index("!TRNS")
    assert "VEND\tAcme\tN" in text and "CUST\tBentley\tN" in text


def test_date_formats():
    line = expense()
    assert "\t2026-11-03\t" in iif_export.build([line], "YYYY-MM-DD", [], [], "x")
    assert "\t11/03/2026\t" in iif_export.build([line], "MM/DD/YYYY", [], [], "x")
    assert "\t03/11/2026\t" in iif_export.build([line], "DD/MM/YYYY", [], [], "x")


def test_tabs_and_newlines_in_text_are_flattened():
    text = build([expense(description="a\tb\nc")])
    assert "a b c" in text and "a\tb" not in text


def test_trns_rows_have_no_docnum_column():
    text = build([expense(cheque_number="1234")])
    assert "DOCNUM" not in text
    assert iif_export.TRNS_HEADER == "!TRNS\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\tPAYMETH\n"
    charge = rows(text, "TRNS\tCREDIT CARD\t")[0]
    # The cheque number moves to the memo instead of a DOCNUM column.
    assert charge[6] == "Rick's supplies (cheque 1234)" and charge[7] == ""


def test_deposit_is_a_bare_trns_row():
    line = ExportLine(
        txn_type="deposit", txn_date="2026-11-10", account="Chequing", amount_cents=4000,
        description="CASH 77", cheque_number="",
    )
    text = build([line])
    assert "TRNS\tDEPOSIT\t2026-11-10\tChequing\t\t40.00\tCASH 77\t\n" in text
    assert "SPL\tDEPOSIT" not in text and text.count("\nENDTRNS\n") == 1 and "DOCNUM" not in text
