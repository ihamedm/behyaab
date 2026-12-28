"""Behyaab API application factory."""

import logging
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from behyaab.analytics import router as analytics_router
from behyaab.answers import router as answers_router
from behyaab.api_keys import router as api_keys_router
from behyaab.auth import router as auth_router
from behyaab.config import settings
from behyaab.dashboard import router as dashboard_router
from behyaab.demo import router as demo_router
from behyaab.directory import router as directory_router
from behyaab.embeddings import Embedder
from behyaab.items import router as items_router
from behyaab.jobs import router as jobs_router
from behyaab.logging_config import setup_logging
from behyaab.roadmap import roadmap_page
from behyaab.search import router as search_router
from behyaab.seller import router as seller_router
from behyaab.widget import router as widget_router
from behyaab.workflow_editor import router as workflow_editor_router
from behyaab.workflow_runtime import router as workflow_runtime_router

logger = logging.getLogger(__name__)
started_at = time.time()
STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(embedder: Embedder | None = None) -> FastAPI:
    setup_logging()
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        debug=settings.debug,
    )
    app.state.embedder = embedder
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(analytics_router)
    app.include_router(answers_router)
    app.include_router(api_keys_router)
    app.include_router(auth_router)
    app.include_router(dashboard_router)
    app.include_router(demo_router)
    app.include_router(directory_router)
    app.include_router(items_router)
    app.include_router(jobs_router)
    app.include_router(search_router)
    app.include_router(seller_router)
    app.include_router(widget_router)
    app.include_router(workflow_editor_router)
    app.include_router(workflow_runtime_router)

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "environment": settings.environment,
            "uptime_seconds": round(time.time() - started_at, 3),
        }

    @app.get("/roadmap", response_class=HTMLResponse, include_in_schema=False)
    async def roadmap() -> HTMLResponse:
        return roadmap_page()

    logger.info("app started", extra={"environment": settings.environment})
    return app


app = create_app()
