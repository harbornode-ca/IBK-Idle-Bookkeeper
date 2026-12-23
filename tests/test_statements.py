import pytest

from ibk.services import qb_imports, qb_settings
from ibk.services import statements as service
from ibk.services.clients import create_client
from ibk.services.extraction import ExtractionError
from ibk.services.statements import StatementError
from helpers import fixture_bytes, pdf_bytes
from conftest import STATEMENT_PAYLOAD, FakeExtractor


@pytest.fixture
def client_id(db, tmp_path):
    client = create_client(db, "Sample Name").id
    upload = qb_imports.analyze_upload(db, tmp_path, 50 * 1024 * 1024, client, "QB", "lists.iif", fixture_bytes())
    qb_imports.apply_import(db, client, upload)
    return client


@pytest.fixture
def upload_dir(tmp_path):
    return tmp_path / "uploads"


def upload_one(db, client_id, upload_dir, *, account="Chequing", reference="STMT NOV26", files=None):
    files = files if files is not None else [("statement.pdf", pdf_bytes())]
    return service.create_uploads(db, upload_dir, 50 * 1024 * 1024, client_id, account, reference, files)


def analyse(db, statement_id, extractor):
    service.process(db, statement_id, extractor, "")


def test_upload_validations(db, client_id, upload_dir):
    with pytest.raises(StatementError, match="Choose the account"):
        upload_one(db, client_id, upload_dir, account="")
    with pytest.raises(StatementError, match="active bank or credit"):
        upload_one(db, client_id, upload_dir, account="Rent")
    with pytest.raises(StatementError, match="Enter a reference"):
        upload_one(db, client_id, upload_dir, reference=" ")
    with pytest.raises(StatementError, match="Choose at least one file"):
        upload_one(db, client_id, upload_dir, files=[])
    with pytest.raises(StatementError, match="only PDF, PNG, and JPEG"):
        upload_one(db, client_id, upload_dir, files=[("notes.docx", b"x")])
    with pytest.raises(StatementError, match="is empty"):
        upload_one(db, client_id, upload_dir, files=[("a.pdf", b"")])
    with pytest.raises(StatementError, match="larger than"):
        service.create_uploads(db, upload_dir, 10, client_id, "Chequing", "X", [("a.pdf", b"x" * 11)])


def test_multiple_files_are_numbered_and_stored(db, client_id, upload_dir):
    ids = upload_one(db, client_id, upload_dir, files=[("a.pdf", pdf_bytes()), ("b.png", b"\x89PNG")])
    names = [db.execute("SELECT reference FROM statements WHERE id = ?", (i,)).fetchone()[0] for i in ids]
    assert names == ["STMT NOV26 (1)", "STMT NOV26 (2)"]
    assert all(p.exists() for p in (upload_dir / "statements").iterdir())


def test_account_kind_comes_from_the_list(db, client_id, upload_dir):
    [bank] = upload_one(db, client_id, upload_dir, account="Chequing")
    [card] = upload_one(db, client_id, upload_dir, account="Credit Cards:Visa")
    assert db.execute("SELECT account_kind FROM statements WHERE id = ?", (bank,)).fetchone()[0] == "bank"
    assert db.execute("SELECT account_kind FROM statements WHERE id = ?", (card,)).fetchone()[0] == "credit"


def test_processing_builds_rows_with_types_and_suggestions(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)

    row = db.execute("SELECT status, period_start FROM statements WHERE id = ?", (statement,)).fetchone()
    assert row["status"] == "analyzed" and row["period_start"] == "2026-11-01"
    assert fake_extractor.calls == [(1, "bank")]

    page = service.review_page(db, client_id, statement)
    types = [r.txn_type for r in page.rows]
    assert types == ["expense", "customer_payment", "transfer", "deposit", "expense"]
    by_desc = {r.description: r for r in page.rows}
    assert by_desc["POS RICKS OFFICE SUPERSTORE 55"].vendor == "Rick's Office Superstore"
    assert by_desc["E-TRANSFER KITCHENER BLADES 556"].customer == "Kitchener Blades"
    assert by_desc["CHEQUE 1234 DANS AUTO EMPORIUM"].vendor == "Dan's Auto Emporium"
    assert by_desc["PAYMENT THANK YOU 9981"].direction == "sending"
    assert "Vendor: name in description" in by_desc["POS RICKS OFFICE SUPERSTORE 55"].match_note


def test_processing_failures_are_recorded(db, client_id, upload_dir):
    [no_ai] = upload_one(db, client_id, upload_dir)
    service.process(db, no_ai, None, "Set the API key.")
    assert db.execute("SELECT status, error FROM statements WHERE id = ?", (no_ai,)).fetchone()[0:2] == ("failed", "Set the API key.")

    [bad] = upload_one(db, client_id, upload_dir)

    class Broken:
        def extract(self, page, **kwargs):
            raise ExtractionError("The AI service returned HTTP 500.")

    analyse(db, bad, Broken())
    assert db.execute("SELECT error FROM statements WHERE id = ?", (bad,)).fetchone()[0] == "The AI service returned HTTP 500."

    [crash] = upload_one(db, client_id, upload_dir)

    class Crash:
        def extract(self, page, **kwargs):
            raise RuntimeError("boom")

    analyse(db, crash, Crash())
    row = db.execute("SELECT status, error FROM statements WHERE id = ?", (crash,)).fetchone()
    assert row["status"] == "failed" and "Unexpected error" in row["error"]


def test_cancel_before_processing_skips_work(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    service.cancel(db, client_id, statement)
    analyse(db, statement, fake_extractor)
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "cancelled"
    assert fake_extractor.calls == []


def test_cancel_during_processing_discards_result(db, client_id, upload_dir):
    [statement] = upload_one(db, client_id, upload_dir)

    class CancelWhileWorking:
        def extract(self, page, **kwargs):
            from ibk.services.extraction import ExtractionResult

            db.execute("UPDATE statements SET cancel_requested = 1 WHERE id = ?", (statement,))
            db.commit()
            return ExtractionResult(STATEMENT_PAYLOAD)

    analyse(db, statement, CancelWhileWorking())
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "cancelled"
    assert db.execute("SELECT COUNT(*) FROM statement_transactions WHERE statement_id = ?", (statement,)).fetchone()[0] == 0


def test_status_rules_for_cancel_retry_archive(db, client_id, upload_dir):
    [statement] = upload_one(db, client_id, upload_dir)
    with pytest.raises(StatementError):
        service.retry(db, client_id, statement)
    with pytest.raises(StatementError, match="Wait for processing"):
        service.archive(db, client_id, statement)
    service.cancel(db, client_id, statement)
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "cancelled"
    assert service.uploaded_count(db, client_id) == 0


def test_groups_and_counts(db, client_id, upload_dir, fake_extractor):
    [a] = upload_one(db, client_id, upload_dir, reference="A")
    [b] = upload_one(db, client_id, upload_dir, reference="B")
    analyse(db, a, fake_extractor)
    grouped = service.groups(db, client_id)
    assert [s.id for s in grouped["analyzed"]] == [a]
    assert [s.id for s in grouped["processing"]] == [b]
    assert service.uploaded_count(db, client_id) == 2
    assert service.status_count(db, client_id, "analyzed") == 1


def test_update_saves_row_learns_and_refreshes_other_rows(db, client_id, upload_dir):
    payload = {**STATEMENT_PAYLOAD, "transactions": [
        {"date": "2026-11-03", "description": "POS RICKS OFFICE SUPERSTORE 55", "amount": -120.00},
        {"date": "2026-11-04", "description": "POS RICKS OFFICE SUPERSTORE 77", "amount": -40.00},
    ]}
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, FakeExtractor(payload))
    rows = service.review_page(db, client_id, statement).rows
    first, second = rows
    assert first.vendor == "Rick's Office Superstore" and second.vendor == "Rick's Office Superstore"
    service.update_transaction(db, client_id, statement, first.id, {
        "txn_type": "expense", "txn_date": "2026-11-03", "amount": "-120.00",
        "description": first.description, "vendor": "Rick's Office Superstore",
        "expense_account": "Supplies:Office", "tax_code": "",
    })
    refreshed = {r.id: r for r in service.review_page(db, client_id, statement).rows}
    assert refreshed[second.id].expense_account == "Supplies:Office"
    assert refreshed[second.id].match_note.startswith("Vendor: learned")


def test_update_validates_input(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    row = service.review_page(db, client_id, statement).rows[0]
    base = {"txn_type": row.txn_type, "txn_date": row.txn_date, "amount": row.amount, "description": row.description}
    with pytest.raises(StatementError, match="not allowed"):
        service.update_transaction(db, client_id, statement, row.id, {**base, "txn_type": "bogus"})
    with pytest.raises(StatementError, match="YYYY-MM-DD"):
        service.update_transaction(db, client_id, statement, row.id, {**base, "txn_date": "03/11/2026"})
    with pytest.raises(StatementError, match="not an amount"):
        service.update_transaction(db, client_id, statement, row.id, {**base, "amount": "abc"})
    with pytest.raises(StatementError, match="not in the lists"):
        service.update_transaction(db, client_id, statement, row.id, {**base, "vendor": "Nobody"})


def fill_complete(db, client_id, statement):
    """Sets every row of the sample statement to a valid, exportable state."""
    rows = service.review_page(db, client_id, statement).rows
    values = {
        "expense": {"vendor": "Rick's Office Superstore", "expense_account": "Supplies:Office", "tax_code": "G"},
    }
    for row in rows:
        form = {"txn_type": row.txn_type, "txn_date": row.txn_date, "amount": row.amount, "description": row.description}
        if row.txn_type == "expense":
            form.update(values["expense"] if "RICKS" in row.description else {
                "vendor": "Dan's Auto Emporium", "expense_account": "Vehicles:Maintenance and Repairs",
            })
        elif row.txn_type == "customer_payment":
            form["customer"] = "Kitchener Blades"
        elif row.txn_type == "transfer":
            form.update({"transfer_account": "Credit Cards:Visa", "direction": "sending"})
        service.update_transaction(db, client_id, statement, row.id, form)
    ids = [row.id for row in service.review_page(db, client_id, statement).rows]
    service.set_transactions_confirmed(db, client_id, statement, ids, True)


def test_finalize_blocks_until_rows_are_complete(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    problems = service.finalize(db, client_id, statement, mark_reviewed=True)
    assert problems and db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "analyzed"

    fill_complete(db, client_id, statement)
    assert service.finalize(db, client_id, statement, mark_reviewed=True) == []
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "reviewed"


def test_export_writes_iif_marks_completed_and_adds_manual_vendor(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    fill_complete(db, client_id, statement)
    service.finalize(db, client_id, statement, mark_reviewed=True)
    assert service.export_problems(db, client_id, statement) == []

    text = service.export_iif(db, client_id, statement, "2026-12-13")
    assert "TRNS\tCHEQUE\t" in text and "TRNS\tPAYMENT\t" in text and "BILL" not in text
    assert "TRNS\tTRANSFER\t" in text
    assert "DEPOSIT" not in text and "CASH 77" not in text
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "completed"

    again = service.export_iif(db, client_id, statement, "2026-12-13")
    assert "TRNS\tCHEQUE\t" in again


def test_export_with_tax_codes_sends_pretax_amount_for_quickbooks_to_calculate(db, client_id, upload_dir, fake_extractor):
    # Coded expenses export as one transaction with the pre-tax amount and the code, so
    # QuickBooks calculates the tax. No IBK tax-split lines and no PST Expenses account.
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    fill_complete(db, client_id, statement)
    db.execute(
        "UPDATE statement_transactions SET tax_code = 'P' "
        "WHERE statement_id = ? AND txn_type = 'expense'", (statement,))
    db.commit()
    service.finalize(db, client_id, statement, mark_reviewed=True)
    assert service.export_problems(db, client_id, statement) == []

    text = service.export_iif(db, client_id, statement, "2026-12-13")
    assert "!SPL\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\tSALESTAXCODE" in text
    assert "PST Expenses" not in text and "TAXCODE\n" not in text.replace("SALESTAXCODE", "")
    spl = [l.split("\t") for l in text.splitlines() if l.startswith("SPL\tCHEQUE\t")]
    ricks = [row for row in spl if row[3] == "Supplies:Office"]
    assert ricks and ricks[0][5] == "111.11" and ricks[0][7] == "P"  # $120.00 pre-tax at 8% PST



def test_manual_vendor_is_exported_as_list_once(db, client_id, upload_dir, fake_extractor):
    qb_settings.add_item(db, client_id, "vendors", "Acme Supply")
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    fill_complete(db, client_id, statement)
    row = next(r for r in service.review_page(db, client_id, statement).rows if r.txn_type == "expense" and "RICKS" in r.description)
    service.update_transaction(db, client_id, statement, row.id, {
        "txn_type": "expense", "txn_date": row.txn_date, "amount": row.amount, "description": row.description,
        "vendor": "Acme Supply", "expense_account": "Supplies:Office", "tax_code": "",
    })
    service.set_transactions_confirmed(db, client_id, statement, [row.id], True)
    service.finalize(db, client_id, statement, mark_reviewed=True)
    text = service.export_iif(db, client_id, statement, "2026-12-13")
    assert "!VEND\tNAME\tHIDDEN" in text and "VEND\tAcme Supply\tN" in text

    [second] = upload_one(db, client_id, upload_dir, reference="STMT DEC26")
    analyse(db, second, FakeExtractor({**STATEMENT_PAYLOAD, "transactions": [
        {"date": "2026-12-01", "description": "POS RICKS OFFICE SUPERSTORE 1", "amount": -20.0}]}))
    other = service.review_page(db, client_id, second).rows[0]
    service.update_transaction(db, client_id, second, other.id, {
        "txn_type": "expense", "txn_date": "2026-12-01", "amount": "-20.00", "description": other.description,
        "vendor": "Acme Supply", "expense_account": "Supplies:Office", "tax_code": "",
    })
    service.set_transactions_confirmed(db, client_id, second, [other.id], True)
    service.finalize(db, client_id, second, mark_reviewed=True)
    text_again = service.export_iif(db, client_id, second, "2026-12-13")
    assert "!VEND" not in text_again


def test_export_stops_on_problems_and_manual_accounts(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    assert "Finalise" in service.export_problems(db, client_id, statement)[0]
    fill_complete(db, client_id, statement)
    qb_settings.add_item(db, client_id, "expense_accounts", "Home Office")
    row = service.review_page(db, client_id, statement).rows[0]
    service.update_transaction(db, client_id, statement, row.id, {
        "txn_type": "expense", "txn_date": row.txn_date, "amount": row.amount, "description": row.description,
        "vendor": "Rick's Office Superstore", "expense_account": "Home Office", "tax_code": "",
    })
    service.finalize(db, client_id, statement, mark_reviewed=True)
    problems = service.export_problems(db, client_id, statement)
    assert any("must be imported from QuickBooks" in p for p in problems)
    with pytest.raises(StatementError):
        service.export_iif(db, client_id, statement, "2026-12-13")


def test_export_filename_is_safe(db, client_id, upload_dir):
    [statement] = upload_one(db, client_id, upload_dir, reference="STMT/NOV 26: final?")
    row = db.execute("SELECT * FROM statements WHERE id = ?", (statement,)).fetchone()
    name = service.export_filename(row)
    assert "/" not in name and ":" not in name and name.endswith(".iif")
    for name in (
        service.export_deposits_filename(row),
        service.statement_csv_filename(row),
        service.export_csv_filename(row),
        service.export_deposits_csv_filename(row),
    ):
        assert "/" not in name and ":" not in name


def test_deposits_export_iif_contains_only_deposits_and_keeps_status(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    fill_complete(db, client_id, statement)
    service.finalize(db, client_id, statement, mark_reviewed=True)

    text = service.export_deposits_iif(db, client_id, statement, "2026-12-13")
    assert "TRNS\tDEPOSIT\t2026-11-10\tChequing\t\t40.00\tDEPOSIT CASH 77" in text
    assert "RICKS" not in text and "DOCNUM" not in text and "SPL\tDEPOSIT" not in text
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "reviewed"


def test_deposits_and_iif_csv_exports_stop_until_finalized(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    with pytest.raises(StatementError):
        service.export_deposits_iif(db, client_id, statement, "2026-12-13")
    with pytest.raises(StatementError):
        service.export_iif_csv(db, client_id, statement)
    with pytest.raises(StatementError):
        service.export_deposits_csv(db, client_id, statement)


def test_statement_csv_lists_every_transaction_with_running_balance(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)

    lines = service.statement_csv(db, client_id, statement).splitlines()
    assert lines[0] == "Date,Description,Debit,Credit,Balance"
    assert lines[1:] == [
        "2026-11-03,POS RICKS OFFICE SUPERSTORE 55,120.00,,-120.00",
        "2026-11-05,E-TRANSFER KITCHENER BLADES 556,,300.00,180.00",
        "2026-11-08,PAYMENT THANK YOU 9981,500.00,,-320.00",
        "2026-11-10,DEPOSIT CASH 77,,40.00,-280.00",
        "2026-11-12,CHEQUE 1234 DANS AUTO EMPORIUM,75.50,,-355.50",
    ]


def test_iif_csv_twins_filter_rows_and_keep_status(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    fill_complete(db, client_id, statement)
    service.finalize(db, client_id, statement, mark_reviewed=True)

    main_csv = service.export_iif_csv(db, client_id, statement)
    assert main_csv.splitlines()[0] == "Date,Description,Debit,Credit,Balance"
    assert "RICKS" in main_csv and "CASH 77" not in main_csv

    deposits_csv = service.export_deposits_csv(db, client_id, statement)
    assert "2026-11-10,DEPOSIT CASH 77,,40.00,40.00" in deposits_csv.splitlines()
    assert "RICKS" not in deposits_csv
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "reviewed"


def test_bank_refund_exports_as_deposit_reversing_expense_and_tax(db, client_id, upload_dir):
    payload = {**STATEMENT_PAYLOAD, "transactions": [
        {"date": "2026-11-03", "description": "RICKS OFFICE SUPERSTORE REFUND 9", "amount": 80.00},
    ]}
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, FakeExtractor(payload))
    row = service.review_page(db, client_id, statement).rows[0]
    assert row.txn_type == "expense" and "Refund" in " ".join(row.flags)

    service.update_transaction(db, client_id, statement, row.id, {
        "txn_type": "expense", "txn_date": "2026-11-03", "amount": "80.00",
        "description": row.description, "vendor": "Rick's Office Superstore",
        "expense_account": "Supplies:Office", "tax_code": "G",
    })
    service.set_transactions_confirmed(db, client_id, statement, [row.id], True)
    assert service.finalize(db, client_id, statement, mark_reviewed=True) == []
    text = service.export_iif(db, client_id, statement, "2026-12-13")
    assert "TRNS\tDEPOSIT\t2026-11-03\tChequing\tRick's Office Superstore\t80.00" in text
    assert "SPL\tDEPOSIT\t2026-11-03\tSupplies:Office\t\t-76.19" in text
    assert "SPL\tDEPOSIT\t2026-11-03\tGST/HST Payable\t\t-3.81\tGST On Purchase 5.0%" in text
    assert "BILL" not in text and "TRNS\tCHECK\t" not in text and "CREDIT CARD" not in text


def test_customer_payments_go_to_undeposited_funds(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    fill_complete(db, client_id, statement)
    service.finalize(db, client_id, statement, mark_reviewed=True)
    text = service.export_iif(db, client_id, statement, "2026-12-13")
    assert "TRNS\tPAYMENT\t2026-11-05\tUndeposited Funds\tKitchener Blades" in text
    assert "Chequing\tKitchener Blades" not in text


def test_archive_and_restore_keep_the_status(db, client_id, upload_dir, fake_extractor):
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, fake_extractor)
    service.archive(db, client_id, statement)
    assert [r.id for r in service.archived_rows(db, client_id)] == [statement]
    assert service.archived_count(db, client_id) == 1
    assert service.groups(db, client_id)["analyzed"] == []

    service.restore(db, client_id, statement)
    assert service.archived_rows(db, client_id) == []
    assert [s.id for s in service.groups(db, client_id)["analyzed"]] == [statement]
    with pytest.raises(StatementError, match="not archived"):
        service.restore(db, client_id, statement)


def test_progress_and_cost_are_recorded_per_page(db, client_id, upload_dir, tmp_path):
    import pymupdf

    document = pymupdf.open()
    for number in range(3):
        document.new_page().insert_text((72, 72), f"Page {number + 1} line")
    pdf = tmp_path / "three.pdf"
    document.save(pdf)
    document.close()
    [statement] = service.create_uploads(db, upload_dir, 50 * 1024 * 1024, client_id, "Chequing", "THREE",
                                         [("three.pdf", pdf.read_bytes())])
    fake = FakeExtractor({"transactions": []}, prompt_tokens=2000, completion_tokens=500, cost_usd=0.07)
    analyse(db, statement, fake)

    assert fake.calls == [(1, "bank"), (2, "bank"), (3, "bank")]
    row = service.get(db, client_id, statement)
    assert (row["status"], row["pages_done"], row["pages_total"]) == ("analyzed", 3, 3)
    assert (row["prompt_tokens"], row["completion_tokens"]) == (6000, 1500)
    assert row["cost_usd"] == pytest.approx(0.21)
    [listed] = service.groups(db, client_id)["analyzed"]
    assert listed.cost_text == "$0.21"


def test_processing_text_shows_page_and_running_cost(db, client_id, upload_dir):
    [statement] = upload_one(db, client_id, upload_dir)
    db.execute("UPDATE statements SET status = 'processing', pages_total = 5, pages_done = 2, cost_usd = 0.07 WHERE id = ?", (statement,))
    db.commit()
    [row] = service.groups(db, client_id)["processing"]
    assert row.progress_text == "Page 2/5 $0.07"
    db.execute("UPDATE statements SET pages_total = 0 WHERE id = ?", (statement,))
    db.commit()
    [row] = service.groups(db, client_id)["processing"]
    assert row.progress_text == "Preparing"


def test_provider_reported_cost_is_used_over_prices(db, client_id, upload_dir):
    [statement] = upload_one(db, client_id, upload_dir)
    fake = FakeExtractor({"transactions": []}, prompt_tokens=10, completion_tokens=10, cost_usd=0.0123)
    analyse(db, statement, fake)
    assert db.execute("SELECT cost_usd FROM statements WHERE id = ?", (statement,)).fetchone()[0] == pytest.approx(0.0123)


def test_processing_logs_each_page_and_the_total(db, client_id, upload_dir, caplog):
    [statement] = upload_one(db, client_id, upload_dir)
    with caplog.at_level("INFO", logger="ibk"):
        analyse(db, statement, FakeExtractor({"transactions": []}, cost_usd=0.07))
    messages = [r.getMessage() for r in caplog.records]
    assert any("page 1/1 $0.07" in m for m in messages)
    assert any("analysed: 1 pages, total $0.07" in m for m in messages)


class CountingDecider:
    model = "counting-decider"

    def __init__(self, name="Accounting Cycle", confidence=0.95):
        self.name = name
        self.confidence = confidence
        self.calls = 0

    def choose(self, state, instructions, options):
        from ibk.services.decisions import Choice

        self.calls += 1
        return Choice(self.name, self.confidence)


def _unmatched_statement(db, client_id, upload_dir):
    payload = {"transactions": [
        {"date": "2026-11-01", "description": "ZZTOP BILLING 1", "amount": -10.0},
        {"date": "2026-11-02", "description": "ZZTOP BILLING 2", "amount": -11.0},
    ]}
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, FakeExtractor(payload))
    return statement


def test_refresh_budget_leaves_rows_pending_then_resumes(db, client_id, upload_dir):
    from ibk.services.matching import AIServices

    statement = _unmatched_statement(db, client_id, upload_dir)
    decider = CountingDecider()
    services = AIServices(decider=decider, threshold=85.0, method="decision")

    service.refresh_suggestions(db, client_id, statement, services, budget_seconds=0)
    page = service.review_page(db, client_id, statement)
    assert page.ai_pending_count == 2
    assert decider.calls == 0
    assert all("AI matching pending" in r.match_note for r in page.rows)

    service.refresh_suggestions(db, client_id, statement, services, budget_seconds=20)
    page = service.review_page(db, client_id, statement)
    assert page.ai_pending_count == 0
    assert all(r.vendor == "Accounting Cycle" for r in page.rows)
    calls_after_first = decider.calls
    assert calls_after_first >= 1

    service.refresh_suggestions(db, client_id, statement, services, budget_seconds=20)
    assert decider.calls == calls_after_first  # cached answers are reused


def test_no_database_lock_held_during_ai_call(db, client_id, upload_dir):
    from ibk.db import connect as connect_db
    from ibk.services.decisions import Choice
    from ibk.services.matching import AIServices

    statement = _unmatched_statement(db, client_id, upload_dir)
    db_path = db.execute("PRAGMA database_list").fetchone()[2]

    class WritingDecider:
        model = "writing-decider"

        def __init__(self):
            self.wrote = False

        def choose(self, state, instructions, options):
            other = connect_db(db_path)
            try:
                other.execute(
                    "UPDATE clients SET updated_at = datetime('now') WHERE id = ?", (client_id,)
                )
                other.commit()
                self.wrote = True
            finally:
                other.close()
            return Choice("Accounting Cycle", 0.95)

    decider = WritingDecider()
    services = AIServices(decider=decider, threshold=85.0, method="decision")
    row = service.review_page(db, client_id, statement).rows[0]
    service.update_transaction(db, client_id, statement, row.id, {
        "txn_type": "expense", "txn_date": row.txn_date, "amount": row.amount,
        "description": row.description, "vendor": "", "expense_account": "", "tax_code": "",
    }, services)
    assert decider.wrote is True
    saved = service.review_page(db, client_id, statement).rows[0]
    assert saved.vendor == "Accounting Cycle"


def test_save_transactions_is_bulk_and_reports_row_errors(db, client_id, upload_dir):
    payload = {"transactions": [
        {"date": "2026-11-01", "description": "ZZTOP BILLING 1", "amount": -10.0},
        {"date": "2026-11-02", "description": "ZZTOP BILLING 2", "amount": -11.0},
    ]}
    [statement] = upload_one(db, client_id, upload_dir)
    analyse(db, statement, FakeExtractor(payload))
    first, second = service.review_page(db, client_id, statement).rows

    errors = service.save_transactions(db, client_id, statement, [
        {"id": first.id, "txn_type": "expense", "txn_date": first.txn_date, "amount": first.amount,
         "description": first.description, "vendor": "Accounting Cycle",
         "expense_account": "", "tax_code": ""},
        {"id": second.id, "txn_type": "expense", "txn_date": "bad", "amount": second.amount,
         "description": second.description, "vendor": "", "expense_account": "", "tax_code": ""},
    ])
    assert errors == {second.id: "Enter the date as YYYY-MM-DD."}
    saved = {r.id: r for r in service.review_page(db, client_id, statement).rows}
    assert saved[first.id].vendor == "Accounting Cycle"
    assert db.execute("SELECT status FROM statements WHERE id = ?", (statement,)).fetchone()[0] == "analyzed"
