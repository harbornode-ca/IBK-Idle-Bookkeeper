from __future__ import annotations

import hmac
import sqlite3
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request

from ibk.db import connect
from ibk.services import auth as auth_service


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = connect(request.app.state.config.database_path)
    try:
        yield conn
    finally:
        conn.close()


def require_workspace_user(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    if user["is_platform_admin"]:
        raise HTTPException(status_code=403, detail="Platform administrators do not have workspace data access.")
    return user


def require_platform_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    if not user["is_platform_admin"]:
        raise HTTPException(status_code=403, detail="Platform administrator access required.")
    return user


def require_organization_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    if user["is_platform_admin"] or not user["is_org_admin"] or user["organization_id"] is None:
        raise HTTPException(status_code=403, detail="Organization administrator access required.")
    return user


def require_current_user(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    return user


def require_client_access(
    request: Request,
    client_id: int,
    conn: sqlite3.Connection = Depends(get_db),
) -> None:
    user = require_workspace_user(request)
    allowed = conn.execute(
        "SELECT 1 FROM clients c JOIN workspace_memberships m "
        "ON m.workspace_id = c.workspace_id "
        "WHERE c.id = ? AND m.user_id = ?",
        (client_id, user["id"]),
    ).fetchone()
    if allowed is None:
        raise HTTPException(status_code=404, detail="Client not found.")


async def require_csrf(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return
    user = require_current_user(request)
    cookie_token = request.cookies.get("ibk_csrf")
    submitted = request.headers.get("x-csrf-token")
    if not submitted and request.headers.get("content-type", "").startswith(
        ("application/x-www-form-urlencoded", "multipart/form-data")
    ):
        form = await request.form()
        submitted = str(form.get("csrf_token", ""))
    if not auth_service.verify_csrf(user, cookie_token, submitted):
        raise HTTPException(status_code=403, detail="This request could not be verified. Reload the page and try again.")


async def require_login_csrf(request: Request) -> None:
    if request.method != "POST":
        return
    form = await request.form()
    cookie_token = request.cookies.get("ibk_login_csrf")
    submitted = str(form.get("csrf_token", ""))
    if (
        not cookie_token
        or not submitted
        or not hmac.compare_digest(cookie_token.encode("utf-8"), submitted.encode("utf-8"))
    ):
        raise HTTPException(status_code=403, detail="This login request could not be verified. Reload the page and try again.")
