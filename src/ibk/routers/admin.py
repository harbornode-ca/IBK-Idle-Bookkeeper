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
    organizations = auth_service.list_organizations(conn)
    workspaces = []
    for row in conn.execute(
        "SELECT w.id, w.name, w.organization_id, o.name AS organization_name "
        "FROM workspaces w JOIN organizations o ON o.id = w.organization_id "
        "ORDER BY o.name COLLATE NOCASE, w.name COLLATE NOCASE"
    ):
        members = list(
            conn.execute(
                "SELECT u.id, u.email, u.active, u.is_org_admin FROM users u "
                "JOIN workspace_memberships m ON m.user_id = u.id "
                "WHERE m.workspace_id = ? ORDER BY u.email COLLATE NOCASE",
                (row["id"],),
            )
        )
        workspaces.append({**dict(row), "members": members})
    users = list(
        conn.execute(
            "SELECT u.id, u.email, u.active, u.is_platform_admin, u.is_org_admin, "
            "u.organization_id, o.name AS organization_name, u.created_at "
            "FROM users u LEFT JOIN organizations o ON o.id = u.organization_id "
            "ORDER BY u.is_platform_admin DESC, o.name COLLATE NOCASE, u.email COLLATE NOCASE"
        )
    )
    return {
        "organizations": organizations,
        "workspaces": workspaces,
        "users": users,
        "error": error,
    }


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def admin_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return templates.TemplateResponse(request, "admin.html", _admin_context(conn))


@router.post("/organizations", response_class=HTMLResponse)
def create_organization(
    request: Request,
    name: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        organization_id = auth_service.create_organization(conn, name)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(conn, request.state.user["id"], "organization.created", "organization", organization_id)
    return RedirectResponse("/admin", status_code=303)


@router.post("/workspaces", response_class=HTMLResponse)
def create_workspace(
    request: Request,
    name: str = Form(""),
    organization_id: int = Form(0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        workspace_id = auth_service.create_workspace(conn, name, organization_id)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "workspace.created",
        "workspace",
        workspace_id,
        {"organization_id": organization_id},
    )
    return RedirectResponse("/admin", status_code=303)


@router.post("/users", response_class=HTMLResponse)
def create_user(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    organization_id: int = Form(0),
    is_org_admin: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        user = auth_service.create_user(
            conn,
            email,
            password,
            organization_id=organization_id or None,
            is_org_admin=is_org_admin,
        )
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "account.created",
        "user",
        user.id,
        {
            "email": user.email,
            "organization_id": user.organization_id,
            "is_org_admin": user.is_org_admin,
        },
    )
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
    workspace = conn.execute(
        "SELECT name, organization_id FROM workspaces WHERE id = ?", (workspace_id,)
    ).fetchone()
    _audit(
        conn,
        request.state.user["id"],
        "workspace.member_added",
        "workspace",
        workspace_id,
        {
            "email": user.email,
            "workspace": workspace["name"],
            "organization_id": workspace["organization_id"],
        },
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
        "SELECT u.email, w.name AS workspace_name, w.organization_id "
        "FROM workspace_memberships m "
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
        {
            "email": member["email"],
            "workspace": member["workspace_name"],
            "organization_id": member["organization_id"],
        },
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
        {"email": user.email, "organization_id": user.organization_id},
    )
    return RedirectResponse("/admin", status_code=303)


@router.post("/users/{user_id}/role")
def update_org_admin(
    request: Request,
    user_id: int,
    is_org_admin: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        user = auth_service.get_user(conn, user_id)
        auth_service.set_org_admin(conn, user_id, is_org_admin)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Account not found.") from exc
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "admin.html", _admin_context(conn, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "account.org_admin_granted" if is_org_admin else "account.org_admin_revoked",
        "user",
        user_id,
        {"email": user.email, "organization_id": user.organization_id},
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
    _audit(
        conn,
        request.state.user["id"],
        "account.password_reset",
        "user",
        user_id,
        {"email": user.email, "organization_id": user.organization_id},
    )
    return RedirectResponse("/admin", status_code=303)
