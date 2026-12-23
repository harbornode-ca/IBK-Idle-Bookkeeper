from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ibk.deps import get_db, require_csrf, require_organization_admin
from ibk.services import auth as auth_service
from ibk.services.auth import AuthError
from ibk.templating import templates

router = APIRouter(
    prefix="/organization",
    dependencies=[Depends(require_organization_admin), Depends(require_csrf)],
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


def _context(conn: sqlite3.Connection, organization_id: int, error: str | None = None) -> dict:
    organization = auth_service.get_organization(conn, organization_id)
    if organization is None:
        raise HTTPException(status_code=404, detail="Organization not found.")
    workspaces = []
    for row in auth_service.organization_workspaces(conn, organization_id):
        members = list(
            conn.execute(
                "SELECT u.id, u.email, u.active, u.is_org_admin FROM users u "
                "JOIN workspace_memberships m ON m.user_id = u.id "
                "WHERE m.workspace_id = ? ORDER BY u.email COLLATE NOCASE",
                (row["id"],),
            )
        )
        workspaces.append({**dict(row), "members": members})
    return {
        "organization": organization,
        "workspaces": workspaces,
        "users": auth_service.organization_users(conn, organization_id),
        "error": error,
    }


def _workspace_in_org(conn: sqlite3.Connection, organization_id: int, workspace_id: int):
    row = conn.execute(
        "SELECT id, name, organization_id FROM workspaces "
        "WHERE id = ? AND organization_id = ?",
        (workspace_id, organization_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    return row


def _user_in_org(conn: sqlite3.Connection, organization_id: int, user_id: int):
    row = conn.execute(
        "SELECT id, email, active, is_org_admin, organization_id FROM users "
        "WHERE id = ? AND organization_id = ?",
        (user_id, organization_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return row


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def organization_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    org_id = request.state.user["organization_id"]
    return templates.TemplateResponse(request, "organization.html", _context(conn, org_id))


@router.post("/workspaces", response_class=HTMLResponse)
def create_workspace(
    request: Request,
    name: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    org_id = request.state.user["organization_id"]
    try:
        workspace_id = auth_service.create_workspace(conn, name, org_id)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "organization.html", _context(conn, org_id, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "workspace.created",
        "workspace",
        workspace_id,
        {"organization_id": org_id},
    )
    return RedirectResponse("/organization", status_code=303)


@router.post("/users", response_class=HTMLResponse)
def create_user(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    org_id = request.state.user["organization_id"]
    try:
        user = auth_service.create_user(conn, email, password, organization_id=org_id)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "organization.html", _context(conn, org_id, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "account.created",
        "user",
        user.id,
        {"email": user.email, "organization_id": org_id},
    )
    return RedirectResponse("/organization", status_code=303)


@router.post("/workspaces/{workspace_id}/members")
def assign_member(
    request: Request,
    workspace_id: int,
    user_id: int = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    org_id = request.state.user["organization_id"]
    workspace = _workspace_in_org(conn, org_id, workspace_id)
    try:
        auth_service.add_member(conn, workspace_id, user_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "organization.html", _context(conn, org_id, str(exc)), status_code=400
        )
    user = auth_service.get_user(conn, user_id)
    _audit(
        conn,
        request.state.user["id"],
        "workspace.member_added",
        "workspace",
        workspace_id,
        {
            "email": user.email,
            "workspace": workspace["name"],
            "organization_id": org_id,
        },
    )
    return RedirectResponse("/organization", status_code=303)


@router.post("/workspaces/{workspace_id}/members/{user_id}/remove")
def remove_member(
    request: Request,
    workspace_id: int,
    user_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    org_id = request.state.user["organization_id"]
    workspace = _workspace_in_org(conn, org_id, workspace_id)
    member = conn.execute(
        "SELECT u.email FROM workspace_memberships m JOIN users u ON u.id = m.user_id "
        "WHERE m.workspace_id = ? AND m.user_id = ? AND u.organization_id = ?",
        (workspace_id, user_id, org_id),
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
        {"email": member["email"], "workspace": workspace["name"], "organization_id": org_id},
    )
    return RedirectResponse("/organization", status_code=303)


@router.post("/users/{user_id}/active")
def update_user_status(
    request: Request,
    user_id: int,
    active: bool = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    org_id = request.state.user["organization_id"]
    target = _user_in_org(conn, org_id, user_id)
    try:
        if target["is_org_admin"]:
            raise AuthError("Organization admins are managed by the platform administrator.")
        auth_service.set_user_active(conn, user_id, active)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "organization.html", _context(conn, org_id, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "account.activated" if active else "account.deactivated",
        "user",
        user_id,
        {"email": target["email"], "organization_id": org_id},
    )
    return RedirectResponse("/organization", status_code=303)


@router.post("/users/{user_id}/password")
def reset_user_password(
    request: Request,
    user_id: int,
    password: str = Form(""),
    confirm_password: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    org_id = request.state.user["organization_id"]
    target = _user_in_org(conn, org_id, user_id)
    try:
        if target["is_org_admin"]:
            raise AuthError("Organization admins are managed by the platform administrator.")
        if password != confirm_password:
            raise AuthError("The passwords do not match.")
        auth_service.set_password(conn, user_id, password)
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "organization.html", _context(conn, org_id, str(exc)), status_code=400
        )
    _audit(
        conn,
        request.state.user["id"],
        "account.password_reset",
        "user",
        user_id,
        {"email": target["email"], "organization_id": org_id},
    )
    return RedirectResponse("/organization", status_code=303)
