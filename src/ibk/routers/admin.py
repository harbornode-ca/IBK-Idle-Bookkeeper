from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ibk.deps import get_db, require_csrf, require_platform_admin
from ibk.services import auth as auth_service
from ibk.services.auth import AuthError
from ibk.templating import templates

router = APIRouter(
    prefix="/admin",
    dependencies=[Depends(require_platform_admin), Depends(require_csrf)],
)


def _audit(
    conn: sqlite3.Connection,
    actor_id: int,
    action: str,
    target_type: str,
    target_id: int | None,
    details: dict | None = None,
) -> None:
    conn.execute(
        "INSERT INTO admin_audit_log (actor_user_id, action, target_type, target_id, details) "
        "VALUES (?, ?, ?, ?, ?)",
        (actor_id, action, target_type, target_id, json.dumps(details or {}, sort_keys=True)),
    )
    conn.commit()


def _admin_context(conn: sqlite3.Connection, error: str | None = None) -> dict:
    workspaces = []
    for row in conn.execute(
        "SELECT id, name, created_at FROM workspaces ORDER BY name COLLATE NOCASE"
    ):
        members = list(
            conn.execute(
                "SELECT u.id, u.email, u.active FROM users u "
                "JOIN workspace_memberships m ON m.user_id = u.id "
                "WHERE m.workspace_id = ? ORDER BY u.email COLLATE NOCASE",
                (row["id"],),
            )
        )
        workspaces.append({**dict(row), "members": members})
    users = list(
        conn.execute(
            "SELECT id, email, active, is_platform_admin, created_at FROM users "
            "ORDER BY is_platform_admin DESC, email COLLATE NOCASE"
        )
    )
    return {"workspaces": workspaces, "users": users, "error": error}


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def admin_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return templates.TemplateResponse(request, "admin.html", _admin_context(conn))


@router.post("/workspaces", response_class=HTMLResponse)
def create_workspace(
    request: Request,
    name: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        workspace_id = auth_service.create_workspace(conn, name)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(conn, request.state.user["id"], "workspace.created", "workspace", workspace_id)
    return RedirectResponse("/admin", status_code=303)


@router.post("/users", response_class=HTMLResponse)
def create_user(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        user = auth_service.create_user(conn, email, password)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(conn, request.state.user["id"], "account.created", "user", user.id, {"email": user.email})
    return RedirectResponse("/admin", status_code=303)


@router.post("/workspaces/{workspace_id}/members")
def assign_member(
    request: Request,
    workspace_id: int,
    user_id: int = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        auth_service.add_member(conn, workspace_id, user_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    user = auth_service.get_user(conn, user_id)
    workspace = conn.execute("SELECT name FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    _audit(
        conn,
        request.state.user["id"],
        "workspace.member_added",
        "workspace",
        workspace_id,
        {"email": user.email, "workspace": workspace["name"]},
    )
    return RedirectResponse("/admin", status_code=303)


@router.post("/workspaces/{workspace_id}/members/{user_id}/remove")
def remove_member(
    request: Request,
    workspace_id: int,
    user_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    member = conn.execute(
        "SELECT u.email, w.name AS workspace_name FROM workspace_memberships m "
        "JOIN users u ON u.id = m.user_id JOIN workspaces w ON w.id = m.workspace_id "
        "WHERE m.workspace_id = ? AND m.user_id = ?",
        (workspace_id, user_id),
    ).fetchone()
    if member is None:
        raise HTTPException(status_code=404, detail="Workspace assignment not found.")
    auth_service.remove_member(conn, workspace_id, user_id)
    _audit(
        conn,
        request.state.user["id"],
        "workspace.member_removed",
        "workspace",
        workspace_id,
        {"email": member["email"], "workspace": member["workspace_name"]},
    )
    return RedirectResponse("/admin", status_code=303)


@router.post("/users/{user_id}/active")
def update_user_status(
    request: Request,
    user_id: int,
    active: bool = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        user = auth_service.get_user(conn, user_id)
        auth_service.set_user_active(conn, user_id, active)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Account not found.") from exc
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "account.activated" if active else "account.deactivated",
        "user",
        user_id,
        {"email": user.email},
    )
    return RedirectResponse("/admin", status_code=303)


@router.post("/users/{user_id}/password")
def reset_user_password(
    request: Request,
    user_id: int,
    password: str = Form(""),
    confirm_password: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        user = auth_service.get_user(conn, user_id)
        if user.is_platform_admin:
            raise AuthError("The platform administrator password can only be reset from the CLI.")
        if password != confirm_password:
            raise AuthError("The passwords do not match.")
        auth_service.set_password(conn, user_id, password)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Account not found.") from exc
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(conn, request.state.user["id"], "account.password_reset", "user", user_id)
    return RedirectResponse("/admin", status_code=303)
