"""Entry point: `uvicorn main:app` from the backend folder."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

# Switch telemetry and SDK tracing off in code too, so direct/sidecar runs outside Docker stay silent.
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("OPENAI_AGENTS_DISABLE_TRACING", "1")

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from api.v1 import analytics, documents, drafts, feedback, local_ops, yahya_system
from core.config import Settings, load_settings
from database.connection import Database
from document_processing.layout_store import LayoutStore
from document_processing.llm_extractor import LLMExtractor
from document_processing.ocr import make_ocr, with_vlm_fallback
from feedback_loop.case_precedents import PrecedentStore
from feedback_loop.chroma_db import CorrectionStore
from feedback_loop.learning_agent import LearningAgent
from services.local_lock import LocalLockManager
from services.privacy import protect_access_log


def create_app(settings: Settings | None = None, extractor=None, ocr_page=None, learning=None,
               layouts=None, precedents=None, draft_llm=None) -> FastAPI:
    """`extractor`, `ocr_page`, `learning`, `layouts`, `precedents` and `draft_llm` can be replaced (tests do); by default
    they come from the settings. Without a configured local model the draft assistant writes its drafts by template."""
    settings = settings or load_settings()
    protect_access_log()      # a national ID typed into a GET query must not reach the access log

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.storage_dir.mkdir(parents=True, exist_ok=True)
        app.state.db = Database(settings.db_url, settings.national_id_hash_key)
        app.state.db.create_tables()
        app.state.layouts = layouts or LayoutStore(app.state.db)
        app.state.local_lock = LocalLockManager(settings.storage_dir)
        yield
        app.state.db.dispose()

    app = FastAPI(title="HR Analysis", lifespan=lifespan)
    app.state.settings = settings
    app.state.local_lock = LocalLockManager(settings.storage_dir)

    if settings.lock_enforce_api:
        @app.middleware("http")
        async def _enforce_local_lock(request, call_next):
            path = request.url.path
            exempt = (
                path == "/health"
                or path.startswith("/local/lock/")
                or path.startswith("/api/v1/local/lock/")
            )
            if not exempt and app.state.local_lock.is_configured():
                if not app.state.local_lock.validate_and_touch(request.headers.get("X-Lock-Token")):
                    return JSONResponse(status_code=423, content={"detail": "Session is locked"})
            return await call_next(request)
    app.state.extractor = extractor or LLMExtractor(settings)
    app.state.ocr_page = ocr_page or make_ocr(settings.ocr_languages)
    read_with_vlm = getattr(app.state.extractor, "read_page", None)
    if settings.vlm_configured and callable(read_with_vlm):     # pages Tesseract is unsure of go to the local vision model
        app.state.ocr_page = with_vlm_fallback(app.state.ocr_page, read_with_vlm)
    app.state.learning = learning or LearningAgent(CorrectionStore(settings.chroma_dir), settings)
    app.state.precedents = precedents or PrecedentStore(settings.precedents_dir)
    complete = getattr(app.state.extractor, "complete", None)
    app.state.draft_llm = draft_llm or (complete if settings.llm_configured and callable(complete) else None)
    app.include_router(documents.router)
    app.include_router(documents.router, prefix="/api/v1", include_in_schema=False)
    app.include_router(feedback.router)
    app.include_router(analytics.router)
    app.include_router(yahya_system.router, prefix="/yahya")
    app.include_router(yahya_system.router, prefix="/api/v1/yahya", include_in_schema=False)
    app.include_router(drafts.router, prefix="/drafts")
    app.include_router(drafts.router, prefix="/api/v1/drafts", include_in_schema=False)
    app.include_router(local_ops.router, prefix="/local")
    app.include_router(local_ops.router, prefix="/api/v1/local", include_in_schema=False)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    return app


app = create_app()
