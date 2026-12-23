from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ibk import __version__
import logging

from ibk.ai import build_ai_services, build_extractor, matching_summary, model_summary, unavailable_reason
from ibk.config import Config
from ibk.db import connect, init_db
from ibk.routers import admin, auth, clients, quickbooks, settings, statements, system
from ibk.services.auth import session_user, workspace_ids
from ibk.services import statements as statement_service
from ibk.services.extraction import Extractor
from ibk.services.matching import AIServices
from ibk.services.logs import setup_logging
from ibk.services.worker import Worker
from ibk.templating import templates

PACKAGE_DIR = Path(__file__).parent
log = logging.getLogger("ibk.app")


def create_app(
    config: Config,
    extractor: Extractor | None = None,
    inline_worker: bool = False,
    ai: AIServices | None = None,
) -> FastAPI:
    ai_extractor = extractor if extractor is not None else build_extractor(config)
    reason = unavailable_reason(config) if extractor is None else ""
    matching = ai if ai is not None else build_ai_services(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(config.log_path)
        log.info("IBK %s starting. Log file: %s", __version__, config.log_path)
        if ai_extractor is not None:
            log.info(model_summary(config))
        else:
            log.info("AI analysis unavailable: %s", reason)
        log.info(matching_summary(matching))
        config.upload_dir.mkdir(parents=True, exist_ok=True)
        init_db(config.database_path, config.upload_dir)
        conn = connect(config.database_path)
        try:
            admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE is_platform_admin = 1 AND active = 1"
            ).fetchone()[0]
            if not admins:
                log.warning(
                    "No platform administrator exists. Start with --admin-email EMAIL "
                    "or set IBK_ADMIN_EMAIL."
                )
            statement_service.recover_interrupted(conn)
            pending = statement_service.pending_ids(conn)
        finally:
            conn.close()
        worker = Worker(config.database_path, ai_extractor, reason, inline=inline_worker, ai=matching)
        app.state.worker = worker
        app.state.matching = matching
        worker.start()
        for statement_id in pending:
            worker.submit(statement_id)
        yield
        worker.stop()

    app = FastAPI(title="IBK - Idle Bookkeeper", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")

    @app.middleware("http")
    async def authentication_context(request: Request, call_next):
        path = request.url.path
        token = request.cookies.get("ibk_session")
        conn = connect(config.database_path)
        try:
            user = session_user(conn, token)
            memberships = workspace_ids(conn, user["id"]) if user and not user["is_platform_admin"] else []
        finally:
            conn.close()
        request.state.user = user
        request.state.session_token = token

        if path == "/health" or path.startswith("/static/") or path in ("/login",):
            return await call_next(request)
        if user is None:
            next_path = request.url.path
            if request.url.query:
                next_path += "?" + request.url.query
            response = RedirectResponse(f"/login?next={quote(next_path)}", status_code=303)
            response.headers["Cache-Control"] = "no-store"
            return response
        if user["must_change_password"] and path not in ("/account/password", "/logout"):
            response = RedirectResponse("/account/password", status_code=303)
            response.headers["Cache-Control"] = "no-store"
            return response
        if user["is_platform_admin"]:
            if path == "/":
                return RedirectResponse("/admin", status_code=303)
            if not (path.startswith("/admin") or path.startswith("/account") or path == "/logout"):
                return templates.TemplateResponse(
                    request,
                    "error.html",
                    {"status": 403, "message": "Platform administrators do not have workspace data access."},
                    status_code=403,
                    headers={"Cache-Control": "no-store"},
                )
        elif path.startswith("/admin"):
            return templates.TemplateResponse(
                request,
                "error.html",
                {"status": 403, "message": "Platform administrator access required."},
                status_code=403,
                headers={"Cache-Control": "no-store"},
            )
        elif not memberships and path not in ("/no-workspace", "/account/password", "/logout"):
            return RedirectResponse("/no-workspace", status_code=303)

        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    app.include_router(system.router)
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(clients.router)
    app.include_router(quickbooks.router)
    app.include_router(settings.router)
    app.include_router(statements.router)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return templates.TemplateResponse(
            request,
            "error.html",
            {"status": exc.status_code, "message": exc.detail},
            status_code=exc.status_code,
        )

    return app
