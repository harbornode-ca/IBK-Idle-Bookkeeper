from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ibk import __version__
import logging

from ibk.ai import build_ai_services, build_extractor, matching_summary, model_summary, unavailable_reason
from ibk.config import Config
from ibk.db import connect, init_db
from ibk.routers import clients, quickbooks, settings, statements, system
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
        init_db(config.database_path)
        conn = connect(config.database_path)
        try:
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
    app.include_router(system.router)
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
