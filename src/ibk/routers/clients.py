from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from ibk.deps import get_db, require_client_access, require_csrf, require_workspace_user
from ibk.services import auth as auth_service
from ibk.services import clients as service
from ibk.services import qb_imports, statements
from ibk.services.clients import Client, ClientError, ClientNotFound
from ibk.templating import templates

router = APIRouter(dependencies=[Depends(require_workspace_user), Depends(require_csrf)])
PREP_FILE = Path(__file__).resolve().parents[3] / "QuickBooks-Prep.IIF"


def _table_context(
    conn: sqlite3.Connection,
    show_archived: bool,
    user_id: int,
    active_workspace_id: int | None = None,
) -> dict[str, Any]:
    workspace_ids = auth_service.workspace_ids(conn, user_id)
    workspaces = auth_service.workspaces_for_user(conn, user_id)
    if active_workspace_id not in workspace_ids:
        active_workspace_id = None
    if active_workspace_id is not None:
        workspace_ids = [active_workspace_id]
    active_workspace_name = next(
        (row["name"] for row in workspaces if row["id"] == active_workspace_id), None
    )
    return {
        "clients": service.list_clients(conn, show_archived, workspace_ids),
        "show_archived": show_archived,
        "archived_count": service.archived_count(conn, workspace_ids),
        "workspaces": workspaces,
        "active_workspace_id": active_workspace_id,
        "active_workspace_name": active_workspace_name,
    }


def _get_client_or_404(conn: sqlite3.Connection, client_id: int) -> Client:
    try:
        return service.get_client(conn, client_id)
    except ClientNotFound as exc:
        raise HTTPException(status_code=404, detail="Client not found.") from exc


def _form_error(request: Request, context: dict[str, Any], message: str) -> HTMLResponse:
    headers = {"HX-Retarget": "#dialog", "HX-Reswap": "innerHTML"}
    return templates.TemplateResponse(
        request,
        "_client_form.html",
        {**context, "error": message},
        headers=headers,
    )


@router.get("/", response_class=HTMLResponse)
def clients_page(request: Request, show_archived: bool = False, conn: sqlite3.Connection = Depends(get_db)):
    return templates.TemplateResponse(
        request,
        "clients_list.html",
        _table_context(
            conn,
            show_archived,
            request.state.user["id"],
            request.state.active_workspace_id,
        ),
    )


@router.get("/quickbooks-prep.IIF")
def quickbooks_prep_iif():
    if not PREP_FILE.is_file():
        raise HTTPException(status_code=404, detail="QuickBooks prep file not found.")
    return Response(
        content=PREP_FILE.read_bytes(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="QuickBooks-Prep.IIF"'},
    )


@router.get("/clients/table", response_class=HTMLResponse)
def clients_table(request: Request, show_archived: bool = False, conn: sqlite3.Connection = Depends(get_db)):
    return templates.TemplateResponse(
        request,
        "_clients_table.html",
        _table_context(
            conn,
            show_archived,
            request.state.user["id"],
            request.state.active_workspace_id,
        ),
    )


@router.get("/clients/new", response_class=HTMLResponse)
def new_client_form(
    request: Request,
    show_archived: bool = False,
    conn: sqlite3.Connection = Depends(get_db),
):
    context = {
        "mode": "add",
        "name": "",
        "error": None,
        "show_archived": show_archived,
        "workspaces": auth_service.workspaces_for_user(conn, request.state.user["id"]),
        "active_workspace_id": request.state.active_workspace_id,
    }
    return templates.TemplateResponse(request, "_client_form.html", context)


@router.post("/clients", response_class=HTMLResponse)
def create_client(
    request: Request,
    name: str = Form(""),
    show_archived: bool = Form(False),
    workspace_id: int = Form(0),
    conn: sqlite3.Connection = Depends(get_db),
):
    workspace_ids = auth_service.workspace_ids(conn, request.state.user["id"])
    active_workspace_id = request.state.active_workspace_id
    if not workspace_id and active_workspace_id in workspace_ids:
        workspace_id = active_workspace_id
    elif not workspace_id and len(workspace_ids) == 1:
        workspace_id = workspace_ids[0]
    if workspace_id not in workspace_ids:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    try:
        service.create_client(conn, name, workspace_id)
    except ClientError as exc:
        context = {
            "mode": "add",
            "name": name,
            "show_archived": show_archived,
            "workspaces": auth_service.workspaces_for_user(conn, request.state.user["id"]),
            "active_workspace_id": active_workspace_id,
        }
        return _form_error(request, context, str(exc))
    return templates.TemplateResponse(
        request,
        "_clients_refresh.html",
        _table_context(
            conn,
            show_archived,
            request.state.user["id"],
            active_workspace_id,
        ),
    )


@router.post("/clients/{client_id}/archive", response_class=HTMLResponse)
def archive_client(
    request: Request,
    client_id: int,
    show_archived: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
    _: None = Depends(require_client_access),
):
    return _set_status(request, conn, client_id, "archived", show_archived)


@router.post("/clients/{client_id}/activate", response_class=HTMLResponse)
def activate_client(
    request: Request,
    client_id: int,
    show_archived: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
    _: None = Depends(require_client_access),
):
    return _set_status(request, conn, client_id, "active", show_archived)


def _set_status(request: Request, conn: sqlite3.Connection, client_id: int, status: str, show_archived: bool):
    _get_client_or_404(conn, client_id)
    service.set_status(conn, client_id, status)
    return templates.TemplateResponse(
        request,
        "_clients_table.html",
        _table_context(
            conn,
            show_archived,
            request.state.user["id"],
            request.state.active_workspace_id,
        ),
    )


@router.get("/clients/{client_id}/rename", response_class=HTMLResponse)
def rename_form(
    request: Request,
    client_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    _: None = Depends(require_client_access),
):
    client = _get_client_or_404(conn, client_id)
    context = {"mode": "rename", "client_id": client.id, "name": client.name, "error": None, "show_archived": False}
    return templates.TemplateResponse(request, "_client_form.html", context)


@router.post("/clients/{client_id}/rename")
def rename_client(
    request: Request,
    client_id: int,
    name: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
    _: None = Depends(require_client_access),
):
    _get_client_or_404(conn, client_id)
    try:
        service.rename_client(conn, client_id, name)
    except ClientError as exc:
        context = {"mode": "rename", "client_id": client_id, "name": name, "show_archived": False}
        return _form_error(request, context, str(exc))
    return Response(status_code=204, headers={"HX-Refresh": "true"})


@router.get("/clients/{client_id}", response_class=HTMLResponse)
def client_page(
    request: Request,
    client_id: int,
    conn: sqlite3.Connection = Depends(get_db),
    _: None = Depends(require_client_access),
):
    client = _get_client_or_404(conn, client_id)
    context = {
        "client": client,
        "qb_last_import": qb_imports.latest_applied_date(conn, client_id),
        "qb_pending_import": qb_imports.pending_import_id(conn, client_id),
        "statement_counts": {
            "uploaded": statements.uploaded_count(conn, client_id),
            "analyzed": statements.status_count(conn, client_id, "analyzed"),
            "reviewed": statements.status_count(conn, client_id, "reviewed"),
            "completed": statements.status_count(conn, client_id, "completed"),
        },
        "exportable": statements.exportable(conn, client_id),
    }
    return templates.TemplateResponse(request, "client.html", context)
