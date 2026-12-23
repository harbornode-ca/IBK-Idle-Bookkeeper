from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ibk.deps import get_db, require_client_access, require_csrf, require_workspace_user
from ibk.services import clients as client_service
from ibk.services import keywords, qb_settings, transactions
from ibk.services.keywords import KeywordError
from ibk.services.qb_settings import SettingsError
from ibk.templating import templates

router = APIRouter(
    prefix="/clients/{client_id}",
    dependencies=[
        Depends(require_workspace_user),
        Depends(require_client_access),
        Depends(require_csrf),
    ],
)

DATE_FORMATS = ("YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY")


def _client_or_404(conn: sqlite3.Connection, client_id: int):
    try:
        return client_service.get_client(conn, client_id)
    except client_service.ClientNotFound as exc:
        raise HTTPException(status_code=404, detail="Client not found.") from exc


def _section_or_404(section: str) -> None:
    if section not in qb_settings.SECTION_KEYS:
        raise HTTPException(status_code=404, detail="Settings list not found.")


def _vendor_default_options(conn: sqlite3.Connection, client_id: int, items) -> dict:
    """Dropdown choices per vendor: active values, plus a saved value that is no longer active."""

    lists = transactions.load_lists(conn, client_id)
    tax_codes = []
    for code in lists.active_tax_codes():
        description = lists.entry("tax_code", code).detail.get("description", "")
        tax_codes.append((code, f"{code} — {description}" if description else code))
    base = {
        "expense_account": [(name, name) for name in lists.active_names("expense_account")],
        "tax_code": tax_codes,
    }
    fields = {
        "expense_account": "default_expense_account",
        "tax_code": "default_tax_code",
    }
    result = {}
    for item in items:
        options = {}
        for key, base_choices in base.items():
            choices = list(base_choices)
            current = getattr(item, fields[key])
            if current and current not in [value for value, _ in choices]:
                choices.append((current, f"{current} (archived)"))
            options[key] = choices
        result[item.id] = options
    return result


def _section_context(conn: sqlite3.Connection, client_id: int, section: str, error: str | None = None) -> dict:
    items = qb_settings.items(conn, client_id, section)
    return {
        "section": section,
        "section_title": qb_settings.SECTION_TITLES[section],
        "items": items,
        "addable": section in qb_settings.ADDABLE,
        "vendor_options": _vendor_default_options(conn, client_id, items) if section == "vendors" else {},
        "error": error,
    }


@router.get("/quickbooks/settings", response_class=HTMLResponse)
def qb_settings_page(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    return templates.TemplateResponse(
        request,
        "qb_settings.html",
        {"client": client, "summary": qb_settings.summary(conn, client_id)},
    )


@router.get("/quickbooks/settings/{section}", response_class=HTMLResponse)
def qb_settings_section(request: Request, client_id: int, section: str, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    _section_or_404(section)
    context = {"client": client, **_section_context(conn, client_id, section)}
    return templates.TemplateResponse(request, "qb_settings_section.html", context)


@router.post("/quickbooks/settings/{section}/add", response_class=HTMLResponse)
def qb_settings_add(
    request: Request,
    client_id: int,
    section: str,
    name: str = Form(""),
    extra: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    client = _client_or_404(conn, client_id)
    _section_or_404(section)
    try:
        qb_settings.add_item(conn, client_id, section, name, extra)
    except SettingsError as exc:
        context = {"client": client, **_section_context(conn, client_id, section, str(exc))}
        return templates.TemplateResponse(request, "qb_settings_section.html", context, status_code=400)
    return RedirectResponse(f"/clients/{client_id}/quickbooks/settings/{section}", status_code=303)


@router.post("/quickbooks/settings/items/{item_id}/defaults", response_class=HTMLResponse)
def qb_settings_defaults(
    request: Request,
    client_id: int,
    item_id: int,
    default_expense_account: str = Form(""),
    default_tax_code: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    client = _client_or_404(conn, client_id)
    try:
        qb_settings.set_vendor_defaults(
            conn, client_id, item_id, default_expense_account, default_tax_code
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Item not found.") from exc
    except SettingsError as exc:
        try:
            section = qb_settings.section_of(conn, client_id, item_id)
        except LookupError:
            section = "vendors"
        context = {"client": client, **_section_context(conn, client_id, section, str(exc))}
        return templates.TemplateResponse(request, "qb_settings_section.html", context, status_code=400)
    return RedirectResponse(f"/clients/{client_id}/quickbooks/settings/vendors", status_code=303)


@router.post("/quickbooks/settings/items/{item_id}/status")
def qb_settings_status(
    client_id: int,
    item_id: int,
    active: bool = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    _client_or_404(conn, client_id)
    try:
        section = qb_settings.section_of(conn, client_id, item_id)
        qb_settings.set_active(conn, client_id, item_id, active)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Item not found.") from exc
    return RedirectResponse(f"/clients/{client_id}/quickbooks/settings/{section}", status_code=303)


def _statement_settings_context(conn: sqlite3.Connection, client_id: int, error: str | None = None) -> dict:
    date_format = conn.execute("SELECT iif_date_format FROM clients WHERE id = ?", (client_id,)).fetchone()[0]
    return {
        "date_format": date_format,
        "date_formats": DATE_FORMATS,
        "lists": [
            {"name": name, "title": keywords.LIST_TITLES[name], "hint": keywords.LIST_HINTS[name],
             "keywords": keywords.keywords(conn, client_id, name)}
            for name in keywords.LISTS
        ],
        "error": error,
    }


@router.get("/statement-settings", response_class=HTMLResponse)
def statement_settings_page(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    context = {"client": client, **_statement_settings_context(conn, client_id)}
    return templates.TemplateResponse(request, "statement_settings.html", context)


@router.post("/statement-settings/date-format")
def statement_date_format(
    client_id: int,
    iif_date_format: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    _client_or_404(conn, client_id)
    if iif_date_format not in DATE_FORMATS:
        raise HTTPException(status_code=400, detail="Unknown date format.")
    conn.execute("UPDATE clients SET iif_date_format = ?, updated_at = datetime('now') WHERE id = ?", (iif_date_format, client_id))
    conn.commit()
    return RedirectResponse(f"/clients/{client_id}/statement-settings", status_code=303)


@router.post("/statement-settings/keywords", response_class=HTMLResponse)
def statement_keyword_add(
    request: Request,
    client_id: int,
    list_name: str = Form(...),
    keyword: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    client = _client_or_404(conn, client_id)
    try:
        keywords.add_keyword(conn, client_id, list_name, keyword)
    except KeywordError as exc:
        context = {"client": client, **_statement_settings_context(conn, client_id, str(exc))}
        return templates.TemplateResponse(request, "statement_settings.html", context, status_code=400)
    return RedirectResponse(f"/clients/{client_id}/statement-settings", status_code=303)


@router.post("/statement-settings/keywords/{keyword_id}/delete")
def statement_keyword_delete(client_id: int, keyword_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _client_or_404(conn, client_id)
    keywords.delete_keyword(conn, client_id, keyword_id)
    return RedirectResponse(f"/clients/{client_id}/statement-settings", status_code=303)
