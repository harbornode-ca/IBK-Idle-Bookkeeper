from __future__ import annotations

import secrets
import sqlite3
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ibk.deps import (
    get_db,
    require_csrf,
    require_current_user,
    require_login_csrf,
)
from ibk.services import auth as auth_service
from ibk.services.auth import AuthError
from ibk.templating import templates

router = APIRouter()


def _landing(user) -> str:
    def value(key: str):
        return user.get(key, False) if isinstance(user, dict) else getattr(user, key, False)

    if value("must_change_password"):
        return "/account/password"
    if value("is_platform_admin"):
        return "/admin"
    if value("is_org_admin"):
        return "/organization"
    return "/"


def _safe_next(value: str) -> str:
    parsed = urlsplit(value)
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(char) < 0x20 for char in value)
        or parsed.netloc
        or parsed.path.startswith("//")
    ):
        return "/"
    return value


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    user = getattr(request.state, "user", None)
    if user is not None:
        return RedirectResponse(_landing(user), status_code=303)
    csrf_token = secrets.token_urlsafe(32)
    response = templates.TemplateResponse(
        request,
        "auth_login.html",
        {"error": None, "next_url": _safe_next(next), "csrf_token": csrf_token},
        headers={"Cache-Control": "no-store"},
    )
    response.set_cookie(
        "ibk_login_csrf",
        csrf_token,
        httponly=True,
        secure=request.app.state.config.secure_cookies,
        samesite="lax",
        path="/",
        max_age=600,
    )
    return response


@router.post("/login", dependencies=[Depends(require_login_csrf)])
def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next: str = Form("/"),
    conn: sqlite3.Connection = Depends(get_db),
):
    ip_address = request.client.host if request.client else "unknown"
    limited = auth_service.login_is_limited(conn, email, ip_address)
    user = None if limited else auth_service.authenticate(conn, email, password)
    if user is None:
        auth_service.record_failed_login(conn, email, ip_address)
        csrf_token = secrets.token_urlsafe(32)
        response = templates.TemplateResponse(
            request,
            "auth_login.html",
            {
                "error": "Email or password is incorrect.",
                "next_url": _safe_next(next),
                "csrf_token": csrf_token,
            },
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
        response.set_cookie(
            "ibk_login_csrf",
            csrf_token,
            httponly=True,
            secure=request.app.state.config.secure_cookies,
            samesite="lax",
            path="/",
            max_age=600,
        )
        return response

    auth_service.clear_login_attempts(conn, email, ip_address)
    token, csrf_token = auth_service.issue_session(conn, user.id)
    target = _safe_next(next)
    if user.must_change_password:
        target = "/account/password"
    elif target == "/":
        target = _landing(user)
    response = RedirectResponse(target, status_code=303)
    secure = request.app.state.config.secure_cookies
    response.set_cookie(
        "ibk_session",
        token,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
        max_age=auth_service.SESSION_HOURS * 60 * 60,
    )
    response.set_cookie(
        "ibk_csrf",
        csrf_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
        max_age=auth_service.SESSION_HOURS * 60 * 60,
    )
    response.delete_cookie("ibk_login_csrf", path="/")
    response.delete_cookie("ibk_workspace", path="/")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/logout",
    dependencies=[Depends(require_current_user), Depends(require_csrf)],
)
def logout(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    auth_service.delete_session(conn, request.cookies.get("ibk_session"))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("ibk_session", path="/")
    response.delete_cookie("ibk_csrf", path="/")
    response.delete_cookie("ibk_login_csrf", path="/")
    response.delete_cookie("ibk_workspace", path="/")
    return response


@router.get("/no-workspace", response_class=HTMLResponse)
def no_workspace(request: Request):
    return templates.TemplateResponse(request, "no_workspace.html", {})


@router.get("/account/password", response_class=HTMLResponse)
def password_page(request: Request, user: dict = Depends(require_current_user)):
    return templates.TemplateResponse(
        request,
        "account_password.html",
        {
            "error": None,
            "user": user,
            "must_change_password": user["must_change_password"],
        },
    )


@router.post(
    "/account/password",
    dependencies=[Depends(require_current_user), Depends(require_csrf)],
)
def change_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = request.state.user
    account = auth_service.find_user_by_email(conn, user["email"])
    if account is None or not auth_service.verify_password(current_password, account["password_hash"]):
        error = "Current password is incorrect."
    elif new_password != confirm_password:
        error = "The new passwords do not match."
    else:
        try:
            auth_service.set_password(conn, user["id"], new_password)
        except AuthError as exc:
            error = str(exc)
        else:
            response = RedirectResponse("/login?password_changed=1", status_code=303)
            response.delete_cookie("ibk_session", path="/")
            response.delete_cookie("ibk_csrf", path="/")
            response.delete_cookie("ibk_workspace", path="/")
            return response
    return templates.TemplateResponse(
        request,
        "account_password.html",
        {
            "error": error,
            "user": user,
            "must_change_password": user["must_change_password"],
        },
        status_code=400,
    )
