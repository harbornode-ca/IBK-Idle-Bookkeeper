import json
import re

from helpers import fixture_bytes, pdf_bytes


def make_client(ai_client, name="Sample Name"):
    response = ai_client.post("/clients", data={"name": name, "show_archived": "0"})
    return re.search(rf'href="/clients/(\d+)">{re.escape(name)}</a>', response.text).group(1)


def import_lists(ai_client, client_id):
    location = ai_client.post(
        f"/clients/{client_id}/quickbooks/import",
        data={"reference": "QB lists"},
        files={"file": ("full-sample-qb.IIF", fixture_bytes(), "application/octet-stream")},
        follow_redirects=False,
    ).headers["location"]
    ai_client.post(f"{location}/apply")


def upload_statement(ai_client, client_id, reference="STMT NOV26", account="Chequing"):
    return ai_client.post(
        f"/clients/{client_id}/statements/upload",
        data={"account": account, "reference": reference},
        files=[("files", ("statement.pdf", pdf_bytes(), "application/pdf"))],
        follow_redirects=False,
    )


def review_action(ai_client, client_id, statement, action, rows=None, confirm=False, finalized=False, **extra):
    payload = json.dumps({"action": action, "rows": rows or [], "confirm": confirm, "finalized": finalized, **extra})
    return ai_client.post(
        f"/clients/{client_id}/statements/{statement}/review-actions",
        data={"payload": payload},
    )


def finalize_statement(ai_client, client_id, statement):
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    ids = [int(value) for value in re.findall(r'data-txn-id="(\d+)"', page)]
    confirmed = review_action(ai_client, client_id, statement, "confirm", ids=ids, confirmed=True)
    assert confirmed.json()["ok"] is True
    return review_action(ai_client, client_id, statement, "complete")


def review_links(ai_client, client_id):
    page = ai_client.get(f"/clients/{client_id}/statements").text
    return re.findall(rf'/clients/{client_id}/statements/(\d+)/review', page)


def test_client_page_locks_statements_until_lists_are_imported(ai_client):
    client_id = make_client(ai_client)
    page = ai_client.get(f"/clients/{client_id}").text
    assert "is-disabled" in page
    assert f'href="/clients/{client_id}/statements/upload"' not in page


def test_upload_page_asks_for_lists_when_none(ai_client):
    client_id = make_client(ai_client)
    page = ai_client.get(f"/clients/{client_id}/statements/upload").text
    assert "No active bank or credit accounts" in page


def test_upload_processes_immediately_with_inline_worker(ai_client, fake_extractor):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    response = upload_statement(ai_client, client_id)
    assert response.status_code == 303
    assert fake_extractor.calls == [(1, "bank")]
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements").text
    assert "STMT NOV26" in page and "Analyzed" in page


def test_upload_errors_are_shown(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    response = ai_client.post(
        f"/clients/{client_id}/statements/upload",
        data={"account": "Chequing", "reference": "X"},
        files=[("files", ("notes.docx", b"x", "application/octet-stream"))],
    )
    assert response.status_code == 400
    assert "only PDF, PNG, and JPEG" in response.text


def test_review_page_and_bulk_save_return_card(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)

    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review")
    assert page.status_code == 200
    assert "POS RICKS OFFICE SUPERSTORE 55" in page.text
    assert "Vendor: name in description" in page.text
    assert "Finalize data" not in page.text
    assert "data-update" not in page.text
    assert "Export IIF" not in page.text

    txn_id = re.search(r'id="txn-(\d+)"', page.text).group(1)
    response = review_action(ai_client, client_id, statement, "save", rows=[{
        "id": int(txn_id), "txn_type": "expense", "txn_date": "2026-11-03", "amount": "-120.00",
        "description": "POS RICKS OFFICE SUPERSTORE 55", "vendor": "Rick's Office Superstore",
        "expense_account": "Supplies:Office", "tax_code": "G"}])
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert f'id="txn-{txn_id}"' in payload["html"]
    assert "Supplies:Office" in payload["html"]


def test_row_save_error_stays_on_card(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    txn_id = re.search(r'id="txn-(\d+)"', page).group(1)
    response = review_action(ai_client, client_id, statement, "save", rows=[{
        "id": int(txn_id), "txn_type": "expense", "txn_date": "bad", "amount": "-1", "description": "x"}])
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert "YYYY-MM-DD" in payload["html"]
    assert 'id="txn-list"' in payload["html"]


def finish_review(ai_client, client_id, statement):
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    ids = re.findall(r'id="txn-(\d+)"', page)
    rows = {
        "POS RICKS": {"txn_type": "expense", "vendor": "Rick's Office Superstore", "expense_account": "Supplies:Office", "tax_code": ""},
        "E-TRANSFER": {"txn_type": "customer_payment", "customer": "Kitchener Blades"},
        "PAYMENT THANK": {"txn_type": "transfer", "transfer_account": "Credit Cards:Visa", "direction": "sending"},
        "DEPOSIT": {"txn_type": "deposit"},
        "CHEQUE": {"txn_type": "expense", "vendor": "Dan's Auto Emporium", "expense_account": "Vehicles:Maintenance and Repairs"},
    }
    descriptions = re.findall(r'name="description" value="([^"]+)"', page)
    dates = re.findall(r'name="txn_date" value="([^"]+)"', page)
    amounts = re.findall(r'name="amount" value="([^"]+)"', page)
    payload_rows = []
    for txn_id, desc, date, amount in zip(ids, descriptions, dates, amounts):
        key = next(k for k in rows if k in desc)
        payload_rows.append({"id": int(txn_id), "txn_date": date, "amount": amount, "description": desc, **rows[key]})
    response = review_action(ai_client, client_id, statement, "save", rows=payload_rows)
    assert response.json()["ok"] is True


def test_complete_requires_all_rows_confirmed_and_valid(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)

    response = review_action(ai_client, client_id, statement, "complete")
    payload = response.json()
    assert payload["ok"] is False and payload["ready_to_finalize"] is False
    assert "Confirm every transaction" in payload["html"]
    assert "redirect" not in payload

    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    ids = [int(value) for value in re.findall(r'data-txn-id="(\d+)"', page)]
    review_action(ai_client, client_id, statement, "confirm", ids=ids, confirmed=True)
    invalid = review_action(ai_client, client_id, statement, "complete")
    assert invalid.json()["ok"] is False
    assert "Review cannot be completed" in invalid.json()["html"]

    review = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert ">Analyzed</span>" in review

    finish_review(ai_client, client_id, statement)
    response = finalize_statement(ai_client, client_id, statement)
    assert response.json()["redirect"] == f"/clients/{client_id}/statements"
    assert statement in review_links(ai_client, client_id)
    assert "Reviewed" in ai_client.get(f"/clients/{client_id}/statements").text


def test_export_downloads_iif_and_marks_completed(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    finish_review(ai_client, client_id, statement)
    finalize_statement(ai_client, client_id, statement)

    response = ai_client.get(f"/clients/{client_id}/statements/{statement}/export")
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")
    body = response.content.decode("cp1252")
    assert "!TRNS\tTRNSTYPE" in body and "TRNS\tCHEQUE\t" in body and "TRNS\tPAYMENT\t" in body
    assert "TRNS\tTRANSFER\t" in body
    assert "Completed" in ai_client.get(f"/clients/{client_id}/statements").text


def test_export_of_unfinished_statement_is_refused(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    response = ai_client.get(f"/clients/{client_id}/statements/{statement}/export")
    assert response.status_code == 400
    assert "Finalise the statement" in response.text


def test_client_export_tool_redirects_to_statement_export(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    finish_review(ai_client, client_id, statement)
    finalize_statement(ai_client, client_id, statement)
    page = ai_client.get(f"/clients/{client_id}").text
    assert "Export Tool" in page and "STMT NOV26" in page
    response = ai_client.get(f"/clients/{client_id}/export?statement={statement}", follow_redirects=False)
    assert response.headers["location"] == f"/clients/{client_id}/statements/{statement}/export"


def test_deposits_iif_downloads_separately(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    finish_review(ai_client, client_id, statement)
    finalize_statement(ai_client, client_id, statement)

    page = ai_client.get(f"/clients/{client_id}").text
    assert "Export Deposits to IIF" in page
    assert f'formaction="/clients/{client_id}/export-deposits"' in page
    response = ai_client.get(f"/clients/{client_id}/statements/{statement}/export-deposits")
    assert response.status_code == 200
    assert "deposits.iif" in response.headers["content-disposition"]
    body = response.content.decode("cp1252")
    assert "TRNS\tDEPOSIT\t" in body and "DEPOSIT CASH 77" in body
    assert "RICKS" not in body and "DOCNUM" not in body
    alias = ai_client.get(f"/clients/{client_id}/export-deposits?statement={statement}", follow_redirects=False)
    assert alias.headers["location"] == f"/clients/{client_id}/statements/{statement}/export-deposits"


def test_statement_csv_downloads_before_finalizing(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)

    assert f'href="/clients/{client_id}/statements/{statement}/export-csv">CSV</a>' in ai_client.get(
        f"/clients/{client_id}/statements"
    ).text
    response = ai_client.get(f"/clients/{client_id}/statements/{statement}/export-csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "statement.csv" in response.headers["content-disposition"]
    lines = response.text.splitlines()
    assert lines[0] == "Date,Description,Debit,Credit,Balance"
    assert "2026-11-10,DEPOSIT CASH 77,,40.00,-280.00" in lines


def test_iif_csv_twins_download_with_same_gating_as_iif(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)

    refused = ai_client.get(f"/clients/{client_id}/statements/{statement}/export-iif-csv")
    assert refused.status_code == 400 and "Finalise the statement" in refused.text

    finish_review(ai_client, client_id, statement)
    finalize_statement(ai_client, client_id, statement)
    page = ai_client.get(f"/clients/{client_id}").text
    assert "Export to CSV" in page and "Export Deposits to CSV" in page

    main_csv = ai_client.get(f"/clients/{client_id}/statements/{statement}/export-iif-csv")
    assert main_csv.status_code == 200 and "iif.csv" in main_csv.headers["content-disposition"]
    assert "RICKS" in main_csv.text and "CASH 77" not in main_csv.text
    deposits_csv = ai_client.get(f"/clients/{client_id}/statements/{statement}/export-deposits-csv")
    assert deposits_csv.status_code == 200 and "deposits.csv" in deposits_csv.headers["content-disposition"]
    assert "DEPOSIT CASH 77" in deposits_csv.text and "RICKS" not in deposits_csv.text

    for alias_name in ("export-iif-csv", "export-deposits-csv"):
        alias = ai_client.get(f"/clients/{client_id}/{alias_name}?statement={statement}", follow_redirects=False)
        assert alias.headers["location"] == f"/clients/{client_id}/statements/{statement}/{alias_name}"


def test_review_page_shows_transaction_counts(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT COUNTS")
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert "data-review-counts" in page
    assert "Completed 0 · Remaining 5 · Total 5" in page
    assert "updateReviewCounts" in ai_client.get("/static/js/app.js").text


def test_archive_hides_statement(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    ai_client.post(f"/clients/{client_id}/statements/{statement}/archive")
    assert review_links(ai_client, client_id) == []


def test_cancel_removes_pending_statement(ai_client, tmp_path):
    from ibk.db import connect
    from ibk.services import statements as service

    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    conn = connect(tmp_path / "data" / "ibk.db")
    [statement] = service.create_uploads(conn, tmp_path / "uploads", 50 * 1024 * 1024, int(client_id),
                                         "Chequing", "STMT PENDING", [("a.pdf", pdf_bytes())])
    conn.close()
    assert "STMT PENDING" in ai_client.get(f"/clients/{client_id}/statements").text
    ai_client.post(f"/clients/{client_id}/statements/{statement}/cancel")
    assert "STMT PENDING" not in ai_client.get(f"/clients/{client_id}/statements").text


def test_statements_page_polls_only_while_pending_or_processing(ai_client, tmp_path):
    from ibk.db import connect
    from ibk.services import statements as service

    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    conn = connect(tmp_path / "data" / "ibk.db")
    [statement] = service.create_uploads(conn, tmp_path / "uploads", 50 * 1024 * 1024, int(client_id),
                                         "Chequing", "STMT WATCH", [("a.pdf", pdf_bytes())])
    conn.close()

    def update(**fields):
        conn = connect(tmp_path / "data" / "ibk.db")
        cols = ", ".join(f"{key} = ?" for key in fields)
        conn.execute(f"UPDATE statements SET {cols} WHERE id = ?", (*fields.values(), statement))
        conn.commit()
        conn.close()

    def tables():
        return ai_client.get(f"/clients/{client_id}/statements/tables")

    marker = f'data-statements-poll="/clients/{client_id}/statements/tables"'
    page = ai_client.get(f"/clients/{client_id}/statements")
    assert marker in page.text  # pending at load: the watcher arms
    assert 'hx-trigger="every 3s"' not in page.text  # the JS watcher replaces the HTMX poll
    fragment = tables()
    assert marker in fragment.text
    assert fragment.headers["cache-control"] == "no-store"

    update(status="processing", pages_total=5, pages_done=2, cost_usd=0.07)
    fragment = tables()
    assert marker in fragment.text
    assert "Page 2/5" in fragment.text

    update(status="analyzed")
    fragment = tables()
    assert marker not in fragment.text  # done: watcher stops on the swapped-in fragment
    assert f'/statements/{statement}/review">Review' in fragment.text

    update(status="failed", error="boom")
    fragment = tables()
    assert marker not in fragment.text  # failed is terminal: must not poll forever
    assert "boom" in fragment.text and "Retry" in fragment.text

    script = ai_client.get("/static/js/app.js").text
    assert "pollStatementsTables" in script and "setInterval(pollStatementsTables, 3000)" in script
    assert "visibilitychange" in script and "statementsPoll" in script


def test_settings_pages_and_actions(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)

    summary = ai_client.get(f"/clients/{client_id}/quickbooks/settings").text
    assert "Vendors" in summary and ">26<" in summary

    section = ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text
    assert "Accounting Cycle" in section and "Date Imported" in section

    response = ai_client.post(f"/clients/{client_id}/quickbooks/settings/vendors/add", data={"name": "Acme Supply"}, follow_redirects=False)
    assert response.status_code == 303
    assert "Acme Supply" in ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text

    bad = ai_client.post(f"/clients/{client_id}/quickbooks/settings/accounts/add", data={"name": "Savings", "extra": ""})
    assert bad.status_code == 400 and "bank or credit" in bad.text

    item_id = re.search(r'/quickbooks/settings/items/(\d+)/status', ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text).group(1)
    ai_client.post(f"/clients/{client_id}/quickbooks/settings/items/{item_id}/status", data={"active": "0"})
    assert "Archived" in ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text


def test_vendor_defaults_second_line_and_save(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)

    page = ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text
    assert page.count("data-vendor-defaults") == 26
    assert "Default expense account" in page and "Default tax code" in page
    assert 'class="primary vendor-defaults-save" disabled>Save</button>' in page

    item_id = re.search(r'/quickbooks/settings/items/(\d+)/defaults', page).group(1)
    response = ai_client.post(
        f"/clients/{client_id}/quickbooks/settings/items/{item_id}/defaults",
        data={"default_expense_account": "Supplies:Office", "default_tax_code": ""},
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text
    form = page.split(f"/items/{item_id}/defaults")[1].split("</form>")[0]
    assert '<option value="Supplies:Office" selected>' in form
    assert 'class="primary vendor-defaults-save" disabled>Save</button>' in form

    bad = ai_client.post(
        f"/clients/{client_id}/quickbooks/settings/items/{item_id}/defaults",
        data={"default_expense_account": "No Such Account", "default_tax_code": ""},
    )
    assert bad.status_code == 400 and "not in the default expense account list" in bad.text

    script = ai_client.get("/static/js/app.js").text
    assert "data-vendor-defaults" in script and "save.disabled" in script


def test_review_save_vendor_default_prompt_endpoint(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT PROMPT")
    [statement] = review_links(ai_client, client_id)

    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert 'id="vendor-defaults-data"' in page and "Office Superstore" in page
    defaults_map = json.loads(re.search(r'id="vendor-defaults-data">(.*?)</script>', page, re.S).group(1))
    assert defaults_map["Rick's Office Superstore"] == {"expense_account": "", "tax_code": ""}
    assert 'id="vendor-default-dialog"' in page and "Save as default?" in page
    assert 'name="expense_account" data-initial-value=' in page
    script = ai_client.get("/static/js/app.js").text
    assert "maybePromptVendorDefault" in script and "save_vendor_default" in script
    assert "vendor-default-dialog" in script and "declinedVendorDefaults" in script

    vendor = "Rick's Office Superstore"
    first = review_action(ai_client, client_id, statement, "save_vendor_default",
                          vendor=vendor, field="expense_account", value="Supplies:Office")
    payload = first.json()
    assert payload["ok"] is True and payload["applied"] is True
    assert payload["defaults"] == {"expense_account": "Supplies:Office", "tax_code": ""}

    second = review_action(ai_client, client_id, statement, "save_vendor_default",
                           vendor=vendor, field="expense_account", value="Vehicles:Maintenance and Repairs")
    payload = second.json()
    assert payload["ok"] is True and payload["applied"] is False
    assert payload["defaults"]["expense_account"] == "Supplies:Office"

    tax = review_action(ai_client, client_id, statement, "save_vendor_default",
                        vendor=vendor, field="tax_code", value="G")
    assert tax.json()["applied"] is True and tax.json()["defaults"]["tax_code"] == "G"

    bad_value = review_action(ai_client, client_id, statement, "save_vendor_default",
                              vendor="Dan's Auto Emporium", field="expense_account", value="No Such Account")
    assert bad_value.status_code == 400 and bad_value.json()["ok"] is False

    missing = review_action(ai_client, client_id, statement, "save_vendor_default",
                            vendor="No Such Vendor", field="expense_account", value="Supplies:Office")
    assert missing.status_code == 404 and missing.json()["ok"] is False

    settings = ai_client.get(f"/clients/{client_id}/quickbooks/settings/vendors").text
    assert '<option value="Supplies:Office" selected>' in settings
    assert '<option value="G" selected>' in settings


def test_statement_settings_keywords_and_date_format(ai_client):
    client_id = make_client(ai_client)
    page = ai_client.get(f"/clients/{client_id}/statement-settings").text
    assert "PAYMENT" in page and "RETURN" in page and "DEPOSIT" in page

    ai_client.post(f"/clients/{client_id}/statement-settings/keywords", data={"list_name": "payment", "keyword": "autopay"})
    assert "AUTOPAY" in ai_client.get(f"/clients/{client_id}/statement-settings").text

    duplicate = ai_client.post(f"/clients/{client_id}/statement-settings/keywords", data={"list_name": "payment", "keyword": "AUTOPAY"})
    assert duplicate.status_code == 400 and "already" in duplicate.text

    ai_client.post(f"/clients/{client_id}/statement-settings/date-format", data={"iif_date_format": "DD/MM/YYYY"})
    assert 'value="DD/MM/YYYY" selected' in ai_client.get(f"/clients/{client_id}/statement-settings").text
    bad = ai_client.post(f"/clients/{client_id}/statement-settings/date-format", data={"iif_date_format": "x"})
    assert bad.status_code == 400


def test_unknown_statement_is_404(ai_client):
    client_id = make_client(ai_client)
    assert ai_client.get(f"/clients/{client_id}/statements/999/review").status_code == 404
    assert ai_client.get(f"/clients/{client_id}/quickbooks/settings/bogus").status_code == 404


def test_restore_archived_statement_from_archived_page(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT RESTORE")
    [statement] = review_links(ai_client, client_id)
    ai_client.post(f"/clients/{client_id}/statements/{statement}/archive")

    archived = ai_client.get(f"/clients/{client_id}/statements/archived").text
    assert "STMT RESTORE" in archived and "Restore" in archived
    assert "Archived (1)" in ai_client.get(f"/clients/{client_id}/statements").text

    response = ai_client.post(f"/clients/{client_id}/statements/{statement}/restore", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/clients/{client_id}/statements/archived"
    assert review_links(ai_client, client_id) == [statement]
    assert "No archived statements." in ai_client.get(f"/clients/{client_id}/statements/archived").text


def test_cost_appears_in_analyzed_table(ai_client):
    client_id = make_client(ai_client, "Cost Client")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT COST")
    page = ai_client.get(f"/clients/{client_id}/statements").text
    assert "<th>Cost</th>" in page
    assert "$0.00" in page


def test_sticky_buttons_have_updating_state(ai_client):
    client_id = make_client(ai_client)
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT BUSY")
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert "data-update" not in page
    # Refresh and sort lead the toolbar, followed by type filters and completion controls.
    bar = page.split('id="review-actions"')[1].split("</form>")[0]
    assert bar.index('data-action="recheck"') < bar.index('id="sort-transactions"')
    assert bar.index('id="sort-transactions"') < bar.index('data-type-filter="expense"')
    assert bar.index('data-type-filter="transfer"') < bar.index('data-action="confirm_selected"')
    assert bar.index("data-show-confirmed") < bar.index('data-action="close"')
    assert bar.index('data-action="close"') < bar.index('data-action="complete"')
    assert "Refresh Matches" in page and "Recheck Matches" not in page
    assert "Sort by Date" in page and "Confirm Selected" in page
    assert "Save &amp; Close" not in page and ">Save</span>" not in page
    assert 'data-action="submit"' not in page and ">Submit</span>" not in page
    assert 'data-action="complete"' in page and 'data-action="close"' in page
    assert 'data-confirm-toggle' in page and 'data-select-txn' in page
    assert "Show Completed" in page
    assert 'data-show-confirmed aria-label="Show confirmed/completed transactions">' in page
    assert re.search(r'class="brand-logo" src="https?://testserver/static/favicon\.png" alt=""', page)
    assert re.search(r'rel="icon" type="image/png" href="https?://testserver/static/favicon\.png\?v=', page)
    logo = ai_client.get("/static/favicon.png")
    assert logo.status_code == 200 and logo.headers["content-type"] == "image/png"
    assert "finalize-dialog" not in page
    assert "Export IIF" not in page
    script = ai_client.get("/static/js/app.js").text
    assert "setStickyBusy" in script and "data-busy-label" in script
    assert "collectDirtyRows" in script
    assert "updateUnsavedNotice" in script and "data-unsaved-notice" in script
    assert "sortTransactions" in script and "applyTransactionFilters" in script
    # Refresh Matches is unavailable while edits are unsaved until card confirmation/save.
    assert 'form.querySelector(\'[data-action="recheck"]\')' in script
    assert "recheck.disabled = busy || dirty" in script
    assert "Confirm or close to save your changes first" in script


def test_recheck_endpoint_reruns_pending_rows(ai_client, tmp_path):
    from ibk.db import connect

    client_id = make_client(ai_client, "Rematch")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT REMATCH")
    [statement] = review_links(ai_client, client_id)
    conn = connect(tmp_path / "data" / "ibk.db")
    conn.execute(
        "UPDATE statement_transactions SET match_note = 'Vendor: AI matching pending' "
        "WHERE statement_id = ? AND txn_type IN ('expense', 'customer_payment')",
        (statement,),
    )
    conn.commit()
    conn.close()

    listed = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert "AI matching pending for" in listed
    assert "Refresh Matches" in listed

    response = review_action(ai_client, client_id, statement, "recheck")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert 'id="txn-list"' in payload["html"]
    assert "AI matching pending for" not in payload["html"]


def test_save_unexpected_error_is_shown_on_card(ai_client, monkeypatch):
    from ibk.services import statements as statements_service

    def boom(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(statements_service, "save_transactions", boom)
    client_id = make_client(ai_client, "Busy")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT BUSY2")
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    txn_id = re.search(r'id="txn-(\d+)"', page).group(1)
    response = review_action(ai_client, client_id, statement, "save", rows=[{
        "id": int(txn_id), "txn_type": "expense", "txn_date": "2026-11-03", "amount": "-1", "description": "x"}])
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert 'id="txn-list"' in payload["html"]
    assert "database is busy" in payload["html"]


def test_credit_payment_row_hides_other_field_groups(ai_client):
    client_id = make_client(ai_client, "CardVis")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT VIS", account="Credit Cards:Visa")
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text

    # Find the Payment (transfer) card and check which groups the server rendered hidden.
    forms = page.split('<fieldset class="txn')[1:]
    payment_card = next(f for f in forms if "PAYMENT THANK YOU" in f)
    assert 'data-types="transfer">' in payment_card
    for group in ("expense", "customer_payment", "deposit"):
        assert f'data-types="{group}" hidden>' in payment_card

    expense_card = next(f for f in forms if "POS RICKS OFFICE SUPERSTORE" in f)
    assert 'data-types="expense">' in expense_card
    assert 'data-types="transfer" hidden>' in expense_card

    script = ai_client.get("/static/js/app.js").text
    assert "applyTypeVisibilityToForm(form)" in script
    assert "?v=" in page  # cache-busted css/js URLs


def test_confirming_multiple_transfers_preserves_each_direction(ai_client):
    client_id = make_client(ai_client, "TransferDirections")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id)
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text

    def card_for(html, description):
        cards = re.split(r'(?=<fieldset class="txn)', html)
        return next(card for card in cards if description in card)

    def transfer_row(card, direction):
        return {
            "id": int(re.search(r'data-txn-id="(\d+)"', card).group(1)),
            "txn_type": "transfer",
            "txn_date": re.search(r'name="txn_date" value="([^"]+)"', card).group(1),
            "amount": re.search(r'name="amount" value="([^"]+)"', card).group(1),
            "description": re.search(r'name="description" value="([^"]+)"', card).group(1),
            "transfer_account": "Credit Cards:Visa",
            "direction": direction,
        }

    sending = transfer_row(card_for(page, "PAYMENT THANK YOU"), "sending")
    receiving = transfer_row(card_for(page, "E-TRANSFER KITCHENER BLADES"), "receiving")
    rows = [sending, receiving]
    response = review_action(
        ai_client,
        client_id,
        statement,
        "confirm",
        rows=rows,
        confirmed=True,
        ids=[row["id"] for row in rows],
    )
    assert response.json()["ok"] is True

    saved_html = response.json()["html"]
    for row, direction in ((sending, "sending"), (receiving, "receiving")):
        card = card_for(saved_html, row["description"])
        assert f'name="direction-{row["id"]}" data-field="direction" value="{direction}" checked' in card
        assert f'data-confirm-toggle checked aria-label="Confirm transaction' in card
    assert f'name="direction-{sending["id"]}"' != f'name="direction-{receiving["id"]}"'


def test_close_saves_without_changing_status(ai_client):
    client_id = make_client(ai_client, "CloseOnly")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT CLOSE")
    [statement] = review_links(ai_client, client_id)

    response = review_action(ai_client, client_id, statement, "close")
    payload = response.json()
    assert payload["ok"] is True
    assert payload["redirect"] == f"/clients/{client_id}/statements"

    review = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert ">Analyzed</span>" in review


def test_close_saves_dirty_edits_as_unconfirmed(ai_client):
    client_id = make_client(ai_client, "CloseWithEdits")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT CLOSE EDIT")
    [statement] = review_links(ai_client, client_id)
    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    txn_id = int(re.search(r'data-txn-id="(\d+)"', page).group(1))

    response = review_action(ai_client, client_id, statement, "close", rows=[{
        "id": txn_id, "txn_type": "expense", "txn_date": "2026-11-03", "amount": "-120",
        "description": "Saved before close", "vendor": "Rick's Office Superstore",
        "expense_account": "Supplies:Office", "tax_code": "",
    }])
    assert response.json()["redirect"] == f"/clients/{client_id}/statements"
    reopened = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    card = reopened.split(f'id="txn-{txn_id}"')[1].split("</fieldset>")[0]
    assert "Saved before close" in card
    assert 'data-confirm-toggle aria-label="Confirm transaction 1"' in card


def test_confirming_cards_saves_them_and_complete_requires_all_cards(ai_client):
    client_id = make_client(ai_client, "SubmitSave")
    import_lists(ai_client, client_id)
    upload_statement(ai_client, client_id, reference="STMT SUBMITSAVE")
    [statement] = review_links(ai_client, client_id)
    finish_review(ai_client, client_id, statement)

    page = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    txn_id = re.search(r'id="txn-(\d+)"', page).group(1)
    first_card = page.split(f'id="txn-{txn_id}"')[1].split("</fieldset>")[0]
    date = re.search(r'name="txn_date" value="([^"]+)"', first_card).group(1)
    amount = re.search(r'name="amount" value="([^"]+)"', first_card).group(1)
    description = re.search(r'name="description" value="([^"]+)"', first_card).group(1)

    step1 = review_action(ai_client, client_id, statement, "confirm", confirmed=True, ids=[int(txn_id)], rows=[{
        "id": int(txn_id), "txn_type": "expense", "txn_date": date, "amount": amount,
        "description": description, "vendor": "Accounting Cycle",
        "expense_account": "Supplies:Office", "tax_code": ""}])
    assert step1.json()["ok"] is True

    # The edit is saved on the card, but the statement isn't complete until every card is confirmed.
    review = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    card = review.split(f'id="txn-{txn_id}"')[1].split("</fieldset>")[0]
    assert '<option value="Accounting Cycle" selected>' in card
    assert "data-confirm-toggle checked" in card
    assert ">Analyzed</span>" in review

    ids = [int(value) for value in re.findall(r'data-txn-id="(\d+)"', review)]
    blocked = review_action(ai_client, client_id, statement, "complete")
    assert blocked.json()["ok"] is False
    assert "Confirm every transaction" in blocked.json()["html"]
    review_action(ai_client, client_id, statement, "confirm", ids=ids, confirmed=True)
    confirmed = review_action(ai_client, client_id, statement, "complete")
    assert confirmed.json()["redirect"] == f"/clients/{client_id}/statements"
    assert "Reviewed" in ai_client.get(f"/clients/{client_id}/statements").text

    # Reopening a Reviewed statement retains its per-transaction confirmation state.
    review = ai_client.get(f"/clients/{client_id}/statements/{statement}/review").text
    assert len(re.findall(r'data-confirm-toggle checked', review)) == len(ids)
