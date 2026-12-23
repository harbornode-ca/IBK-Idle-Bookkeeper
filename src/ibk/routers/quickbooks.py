from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from ibk.deps import get_db, require_client_access, require_csrf, require_workspace_user
from ibk.services import clients as client_service
from ibk.services import qb_imports
from ibk.services.qb_imports import QbImportError
from ibk.templating import templates

router = APIRouter(
    prefix="/clients/{client_id}/quickbooks",
    dependencies=[
        Depends(require_workspace_user),
        Depends(require_client_access),
        Depends(require_csrf),
    ],
)

MB = 1024 * 1024


def _client_or_404(conn: sqlite3.Connection, client_id: int):
    try:
        return client_service.get_client(conn, client_id)
    except client_service.ClientNotFound as exc:
        raise HTTPException(status_code=404, detail="Client not found.") from exc


def _import_or_404(conn: sqlite3.Connection, client_id: int, import_id: int):
    try:
        return qb_imports.review(conn, client_id, import_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="QuickBooks import not found.") from exc


@router.get("/import", response_class=HTMLResponse)
def import_page(request: Request, client_id: int, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    return templates.TemplateResponse(
        request,
        "quickbooks_import.html",
        {"client": client, "error": None, "reference": "", "max_mb": request.app.state.config.max_upload_mb},
    )


@router.post("/import")
def upload_import(
    request: Request,
    client_id: int,
    reference: str = Form(""),
    file: UploadFile | None = File(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    client = _client_or_404(conn, client_id)
    config = request.app.state.config
    max_bytes = config.max_upload_mb * MB
    data = file.file.read(max_bytes + 1) if file is not None else b""
    try:
        import_id = qb_imports.analyze_upload(
            conn,
            config.upload_dir,
            max_bytes,
            client_id,
            reference,
            file.filename if file is not None else "",
            data,
        )
    except QbImportError as exc:
        return templates.TemplateResponse(
            request,
            "quickbooks_import.html",
            {"client": client, "error": str(exc), "reference": reference, "max_mb": config.max_upload_mb},
            status_code=400,
        )
    return RedirectResponse(f"/clients/{client_id}/quickbooks/imports/{import_id}", status_code=303)


@router.get("/imports/{import_id}", response_class=HTMLResponse)
def review_page(request: Request, client_id: int, import_id: int, conn: sqlite3.Connection = Depends(get_db)):
    client = _client_or_404(conn, client_id)
    review = _import_or_404(conn, client_id, import_id)
    pending = qb_imports.pending_import_id(conn, client_id) == import_id
    return templates.TemplateResponse(
        request,
        "quickbooks_review.html",
        {"client": client, "review": review, "pending": pending},
    )


@router.post("/imports/{import_id}/apply")
def apply_import(client_id: int, import_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _client_or_404(conn, client_id)
    _import_or_404(conn, client_id, import_id)
    try:
        qb_imports.apply_import(conn, client_id, import_id)
    except QbImportError:
        pass
    return RedirectResponse(f"/clients/{client_id}", status_code=303)


@router.post("/imports/{import_id}/discard")
def discard_import(client_id: int, import_id: int, conn: sqlite3.Connection = Depends(get_db)):
    _client_or_404(conn, client_id)
    _import_or_404(conn, client_id, import_id)
    qb_imports.discard_import(conn, client_id, import_id)
    return RedirectResponse(f"/clients/{client_id}", status_code=303)
