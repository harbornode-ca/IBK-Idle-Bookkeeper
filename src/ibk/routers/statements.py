from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ibk.deps import get_db
from ibk.services import clients as client_service
from ibk.services import qb_settings, statements as service
from ibk.services.statements import StatementError
from ibk.services.transactions import Lists
from ibk.templating import templates

router = APIRouter(prefix="/clients/{client_id}")
MB = 1024 * 1024
log = logging.getLogger("ibk.statements")


def _client_or_404(conn: sqlite3.Connection, client_id: int):
    try:
        return client_service.get_client(conn, client_id)
    except client_service.ClientNotFound as exc:
        raise HTTPException(status_code=404, detail="Client not found.") from exc


def _statement_or_404(conn: sqlite3.Connection, client_id: int, statement_id: int) -> sqlite3.Row:
    try:
        return service.get(conn, client_id, statement_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Statement not found.") from exc


def _options(lists: Lists, row, statement: sqlite3.Row) -> dict[str, list[tuple[str, str]]]:
    """Dropdown choices for one row. Archived values already on the row stay selectable and are marked."""

    def choices(kind: str, current: str, names: list[str] | None = None) -> list[tuple[str, str]]:
        active = names if names is not None else lists.active_names(kind)
        result = [(name, name) for name in active]
        if current and current not in active:
            result.append((current, f"{current} (archived)"))
        return result

    accounts = [
        name
        for name in lists.active_names("bank_account") + lists.active_names("credit_account")
        if name != statement["account_name"]
    ]

    def tax_code_choices(current: str) -> list[tuple[str, str]]:
        active = lists.active_tax_codes()
        result = []
        for code in active:
            description = lists.entry("tax_code", code).detail.get("description", "")
            result.append((code, f"{code} — {description}" if description else code))
        if current and current not in active:
            result.append((current, f"{current} (archived)"))
        return result

    return {
        "vendor": choices("vendor", row.vendor),
        "customer": choices("customer", row.customer),
        "expense_account": choices("expense_account", row.expense_account),
        "tax_code": tax_code_choices(row.tax_code),
        "transfer_account": choices("transfer_account", row.transfer_account, accounts),
    }


def _vendor_defaults_map(lists: Lists) -> dict[str, dict[str, str]]:
    """Stored vendor defaults by vendor name, for the review page's save-as-default prompt."""

    return {
        name: {
            "expense_account": entry.default_expense_account,
            "tax_code": entry.default_tax_code,
        }
        for name, entry in lists.entries.get("vendor", {}).items()
    }


def _review_context(conn: sqlite3.Connection, client_id: int, statement_id: int, messages: list[str] | None = None) -> dict:
    client = _client_or_404(conn, client_id)
    page = service.review_page(conn, client_id, statement_id)
    options = {row.id: _options(page.lists, row, page.statement) for row in page.rows}
    return {
        "client": client,
        "client_id": client_id,
        "statement": page.statement,
        "account_kind": page.account_kind,
        "rows": page.rows,
        "options": options,
        "type_options": page.type_options,
        "directions_for_bank": page.account_kind == "bank",
        "messages": messages or [],
        "ai_pending_count": page.ai_pending_count,
        "vendor_defaults_map": _vendor_defaults_map(page.lists),
        "error": None,
    }


def _table_context(conn: sqlite3.Connection, client_id: int) -> dict:
    grouped = service.groups(conn, client_id)
    # Failed items sit in the "processing" display group but are terminal, so they
    # must not keep the statements page polling. Only pending/processing are active.
    polling = any(item.status in ("pending", "processing") for item in grouped["processing"])
    return {"client": _client_or_404(conn, client_id), "groups": grouped, "polling": polling}


def _statements_page_context(conn: sqlite3.Connection, client_id: int) -> dict:
    return {**_table_context(conn, client_id), "archived_count": service.archived_count(conn, client_id)}


@router.get("/statements", response_class=HTMLResponse)
def statements_page(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    return templates.TemplateResponse(request, "statements.html", _statements_page_context(conn, client_id))


@router.get("/statements/archived", response_class=HTMLResponse)
def archived_page(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    context = {"client": client, "rows": service.archived_rows(conn, client_id)}
    return templates.TemplateResponse(request, "statements_archived.html", context)


@router.post("/statements/{statement_id}/restore")
def restore_statement(client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _statement_or_404(conn, client_id, statement_id)
    try:
        service.restore(conn, client_id, statement_id)
    except StatementError:
        pass
    return RedirectResponse(f"/clients/{client_id}/statements/archived", status_code=303)


@router.get("/statements/tables", response_class=HTMLResponse)
def statements_tables(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    return templates.TemplateResponse(
        request, "_statement_tables.html", _table_context(conn, client_id), headers={"Cache-Control": "no-store"}
    )


@router.get("/statements/upload", response_class=HTMLResponse)
def upload_page(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    context = {
        "client": client,
        "accounts": service.usable_accounts(conn, client_id),
        "error": None,
        "reference": "",
        "account": "",
        "max_mb": request.app.state.config.max_upload_mb,
    }
    return templates.TemplateResponse(request, "statements_upload.html", context)


@router.post("/statements/upload")
def upload_statements(
    request: Request,
    client_id: int,
    account: str = Form(""),
    reference: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    conn: sqlite3.Connection = Depends(get_db),
):
    client = _client_or_404(conn, client_id)
    config = request.app.state.config
    max_bytes = config.max_upload_mb * MB
    loaded = []
    for upload in files:
        loaded.append((upload.filename or "", upload.file.read(max_bytes + 1)))
    try:
        ids = service.create_uploads(conn, config.upload_dir, max_bytes, client_id, account, reference, loaded)
    except StatementError as exc:
        context = {
            "client": client,
            "accounts": service.usable_accounts(conn, client_id),
            "error": str(exc),
            "reference": reference,
            "account": account,
            "max_mb": config.max_upload_mb,
        }
        return templates.TemplateResponse(request, "statements_upload.html", context, status_code=400)
    worker = request.app.state.worker
    for statement_id in ids:
        worker.submit(statement_id)
    return RedirectResponse(f"/clients/{client_id}/statements", status_code=303)


@router.post("/statements/{statement_id}/cancel")
def cancel_statement(client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _statement_or_404(conn, client_id, statement_id)
    try:
        service.cancel(conn, client_id, statement_id)
    except StatementError:
        pass
    return RedirectResponse(f"/clients/{client_id}/statements", status_code=303)


@router.post("/statements/{statement_id}/retry")
def retry_statement(request: Request, client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _statement_or_404(conn, client_id, statement_id)
    try:
        service.retry(conn, client_id, statement_id)
    except StatementError:
        pass
    else:
        request.app.state.worker.submit(statement_id)
    return RedirectResponse(f"/clients/{client_id}/statements", status_code=303)


@router.post("/statements/{statement_id}/archive")
def archive_statement(client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _statement_or_404(conn, client_id, statement_id)
    try:
        service.archive(conn, client_id, statement_id)
    except StatementError:
        pass
    return RedirectResponse(f"/clients/{client_id}/statements", status_code=303)


@router.get("/statements/{statement_id}/review", response_class=HTMLResponse)
def review_page(request: Request, client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    statement = _statement_or_404(conn, client_id, statement_id)
    if statement["status"] in ("pending", "processing", "failed", "cancelled"):
        return RedirectResponse(f"/clients/{client_id}/statements", status_code=303)
    return templates.TemplateResponse(request, "statement_review.html", _review_context(conn, client_id, statement_id))


def _list_context(
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    errors: dict[int, str] | None = None,
    messages: list[str] | None = None,
) -> dict:
    statement = _statement_or_404(conn, client_id, statement_id)
    page = service.review_page(conn, client_id, statement_id)
    return {
        "client_id": client_id,
        "statement": statement,
        "account_kind": page.account_kind,
        "rows": page.rows,
        "options": {row.id: _options(page.lists, row, statement) for row in page.rows},
        "type_options": page.type_options,
        "errors": errors or {},
        "list_messages": messages or [],
        "ai_pending_count": page.ai_pending_count,
        "error": None,
    }


def _render_list_html(
    request: Request,
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    errors: dict[int, str] | None = None,
    messages: list[str] | None = None,
) -> str:
    context = _list_context(conn, client_id, statement_id, errors, messages)
    response = templates.TemplateResponse(request, "_review_list.html", context)
    return response.body.decode("utf-8")


@router.post("/statements/{statement_id}/review-actions")
def review_actions(
    request: Request,
    client_id: int,
    statement_id: int,
    payload: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Actions for the review page: save/confirm cards, refresh matches, complete, or close."""
    _statement_or_404(conn, client_id, statement_id)
    try:
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise ValueError("payload must be an object")
    except (TypeError, ValueError):
        html = _render_list_html(request, conn, client_id, statement_id,
                                 messages=["Could not read the submitted changes. Please try again."])
        return JSONResponse({"ok": False, "html": html}, status_code=400)

    action = str(data.get("action", ""))
    rows = data.get("rows") if isinstance(data.get("rows"), list) else []
    statements_url = f"/clients/{client_id}/statements"

    def blocked(messages: list[str], errors: dict[int, str] | None = None) -> JSONResponse:
        html = _render_list_html(request, conn, client_id, statement_id, errors=errors, messages=messages)
        return JSONResponse({"ok": False, "action": action, "ready_to_finalize": False, "html": html, "messages": messages})

    try:
        if action == "save_vendor_default":
            vendor = str(data.get("vendor", "")).strip()
            field = str(data.get("field", "")).strip()
            value = str(data.get("value", "")).strip()
            try:
                applied, defaults = qb_settings.set_vendor_default_if_blank(
                    conn, client_id, vendor, field, value
                )
            except LookupError:
                return JSONResponse({"ok": False, "action": action, "error": "Vendor not found."}, status_code=404)
            except qb_settings.SettingsError as exc:
                return JSONResponse({"ok": False, "action": action, "error": str(exc)}, status_code=400)
            return JSONResponse(
                {"ok": True, "action": action, "applied": applied, "vendor": vendor, "field": field, "defaults": defaults}
            )

        if action not in ("save", "recheck", "confirm", "complete", "close"):
            return JSONResponse({"ok": False, "html": _render_list_html(request, conn, client_id, statement_id)}, status_code=400)

        errors = service.save_transactions(conn, client_id, statement_id, rows) if rows else {}
        if errors:
            html = _render_list_html(request, conn, client_id, statement_id, errors=errors)
            return JSONResponse({"ok": False, "action": action, "ready_to_finalize": False, "html": html, "errors": errors})

        if action == "close":
            return JSONResponse({"ok": True, "action": action, "redirect": statements_url})

        if action == "confirm":
            try:
                raw_ids = data.get("ids")
                txn_ids = (
                    [int(txn_id) for txn_id in raw_ids]
                    if isinstance(raw_ids, list)
                    else [int(row["id"]) for row in rows]
                )
            except (KeyError, TypeError, ValueError):
                return blocked(["Could not confirm the selected transactions. Please try again."])
            service.set_transactions_confirmed(
                conn, client_id, statement_id, txn_ids, bool(data.get("confirmed"))
            )
            html = _render_list_html(request, conn, client_id, statement_id)
            return JSONResponse({"ok": True, "action": action, "html": html})

        if action == "complete":
            if not service.all_transactions_confirmed(conn, statement_id):
                return blocked(["Confirm every transaction before completing this review."])
            problems = service.finalize(conn, client_id, statement_id, mark_reviewed=True)
            if problems:
                messages = ["Review cannot be completed. Fix these rows first."] + [
                    f"Row {position}: {text}" for position, texts in problems for text in texts
                ]
                return blocked(messages)
            return JSONResponse(
                {"ok": True, "action": action, "ready_to_finalize": True, "redirect": statements_url}
            )

        if action == "recheck":
            service.refresh_suggestions(conn, client_id, statement_id, request.app.state.matching)
            html = _render_list_html(request, conn, client_id, statement_id)
            return JSONResponse({"ok": True, "action": action, "html": html})

        html = _render_list_html(request, conn, client_id, statement_id)
        return JSONResponse({"ok": True, "action": action, "html": html})
    except StatementError as exc:
        return blocked([str(exc)])
    except Exception:
        log.exception("Review action %r failed for statement %s", action, statement_id)
        return blocked(["Could not save these changes because the database is busy. Please try again."])


def _download(text: str, filename: str, *, media_type: str = "application/octet-stream", encoding: str = "cp1252") -> Response:
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    return Response(
        content=text.encode(encoding, errors="replace"),
        media_type=media_type,
        headers=headers,
    )


def _export_blocked(request: Request, conn: sqlite3.Connection, client_id: int, statement_id: int, messages: list[str]):
    return templates.TemplateResponse(
        request,
        "statement_review.html",
        _review_context(conn, client_id, statement_id, ["Export stopped. Fix these rows first."] + messages),
        status_code=400,
    )


@router.get("/statements/{statement_id}/export")
def export_statement(request: Request, client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    statement = _statement_or_404(conn, client_id, statement_id)
    messages = service.export_problems(conn, client_id, statement_id)
    if messages:
        return _export_blocked(request, conn, client_id, statement_id, messages)
    text = service.export_iif(conn, client_id, statement_id, date.today().isoformat())
    return _download(text, service.export_filename(statement))


@router.get("/statements/{statement_id}/export-deposits")
def export_deposits_statement(request: Request, client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    statement = _statement_or_404(conn, client_id, statement_id)
    messages = service.export_problems(conn, client_id, statement_id)
    if messages:
        return _export_blocked(request, conn, client_id, statement_id, messages)
    text = service.export_deposits_iif(conn, client_id, statement_id, date.today().isoformat())
    return _download(text, service.export_deposits_filename(statement))


@router.get("/statements/{statement_id}/export-csv")
def export_statement_csv(client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    statement = _statement_or_404(conn, client_id, statement_id)
    text = service.statement_csv(conn, client_id, statement_id)
    return _download(text, service.statement_csv_filename(statement), media_type="text/csv", encoding="utf-8")


@router.get("/statements/{statement_id}/export-iif-csv")
def export_iif_csv_statement(request: Request, client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    statement = _statement_or_404(conn, client_id, statement_id)
    messages = service.export_problems(conn, client_id, statement_id)
    if messages:
        return _export_blocked(request, conn, client_id, statement_id, messages)
    text = service.export_iif_csv(conn, client_id, statement_id)
    return _download(text, service.export_csv_filename(statement), media_type="text/csv", encoding="utf-8")


@router.get("/statements/{statement_id}/export-deposits-csv")
def export_deposits_csv_statement(request: Request, client_id: int, statement_id: int, conn: sqlite3.Connection = Depends(get_db)):
    statement = _statement_or_404(conn, client_id, statement_id)
    messages = service.export_problems(conn, client_id, statement_id)
    if messages:
        return _export_blocked(request, conn, client_id, statement_id, messages)
    text = service.export_deposits_csv(conn, client_id, statement_id)
    return _download(text, service.export_deposits_csv_filename(statement), media_type="text/csv", encoding="utf-8")


def _client_export_redirect(client_id: int, statement: int | None, conn: sqlite3.Connection, suffix: str):
    _client_or_404(conn, client_id)
    if statement is None:
        return RedirectResponse(f"/clients/{client_id}", status_code=303)
    _statement_or_404(conn, client_id, statement)
    return RedirectResponse(f"/clients/{client_id}/statements/{statement}/{suffix}", status_code=303)


@router.get("/export")
def export_from_client(client_id: int, statement: int | None = None, conn: sqlite3.Connection = Depends(get_db)):
    return _client_export_redirect(client_id, statement, conn, "export")


@router.get("/export-deposits")
def export_deposits_from_client(client_id: int, statement: int | None = None, conn: sqlite3.Connection = Depends(get_db)):
    return _client_export_redirect(client_id, statement, conn, "export-deposits")


@router.get("/export-iif-csv")
def export_iif_csv_from_client(client_id: int, statement: int | None = None, conn: sqlite3.Connection = Depends(get_db)):
    return _client_export_redirect(client_id, statement, conn, "export-iif-csv")


@router.get("/export-deposits-csv")
def export_deposits_csv_from_client(client_id: int, statement: int | None = None, conn: sqlite3.Connection = Depends(get_db)):
    return _client_export_redirect(client_id, statement, conn, "export-deposits-csv")
