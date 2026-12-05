from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.assistant.email.worker import email_sync_loop
from app.config import get_settings
from app.crm import models as _crm_models  # Register additive CRM tables in Base metadata.
from app.crm.import_routes import router as crm_import_router
from app.crm.routes import router as crm_router
from app.db import Base, SessionLocal, engine, ensure_schema_compatibility
from app.routers import (
    agenda,
    assistant,
    board,
    clients,
    email_review,
    financeiro,
    imports,
    pages,
    promotions,
    proposal_files,
    proposals,
    services,
    users,
    whatsapp_webhook,
)
from app.security.auth import (
    LoginRateLimiter,
    assert_auth_ready,
    configure_authentication,
)
from app.security.routes import router as auth_router
from app.services.email_review_service import backfill_existing_email_drafts
from app.services.finance_archive_worker import finance_archive_loop
from app.services.storage_service import ensure_directory

settings = get_settings()
ensure_directory(settings.output_dir)
ensure_directory(settings.template_doc_path.parent)
ensure_directory(settings.technical_report_template_path.parent)

app = FastAPI(title=settings.app_name)
app.state.settings = settings
app.state.auth_session_factory = SessionLocal
app.state.auth_login_window_seconds = settings.auth_login_window_seconds
app.state.login_rate_limiter = LoginRateLimiter(
    max_attempts=settings.auth_login_attempts,
    window_seconds=settings.auth_login_window_seconds,
)
configure_authentication(
    app,
    settings,
    session_factory=SessionLocal,
    rate_limiter=app.state.login_rate_limiter,
)
_email_sync_task: asyncio.Task[None] | None = None
_finance_archive_task: asyncio.Task[None] | None = None


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.on_event("startup")
async def on_startup() -> None:
    global _email_sync_task, _finance_archive_task
    if settings.auth_enabled:
        assert_auth_ready(SessionLocal)
    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility()
    if settings.background_jobs_enabled:
        with SessionLocal() as db:
            backfill_existing_email_drafts(db)
    ensure_directory(settings.output_dir)
    ensure_directory(settings.template_doc_path.parent)
    ensure_directory(settings.technical_report_template_path.parent)
    if settings.background_jobs_enabled and _finance_archive_task is None:
        _finance_archive_task = asyncio.create_task(finance_archive_loop())
    if settings.background_jobs_enabled and settings.email_sync_enabled and _email_sync_task is None:
        _email_sync_task = asyncio.create_task(email_sync_loop(settings, assistant.get_email_reader))


@app.on_event("shutdown")
async def on_shutdown() -> None:
    global _email_sync_task, _finance_archive_task
    if _finance_archive_task is not None:
        _finance_archive_task.cancel()
        try:
            await _finance_archive_task
        except asyncio.CancelledError:
            pass
        _finance_archive_task = None
    if _email_sync_task is not None:
        _email_sync_task.cancel()
        try:
            await _email_sync_task
        except asyncio.CancelledError:
            pass
        _email_sync_task = None


templates_dir = Path(__file__).resolve().parent / "templates_web"
static_dir = Path(__file__).resolve().parent / "static"
app.state.templates = Jinja2Templates(directory=str(templates_dir))

app.mount("/assets", StaticFiles(directory=str(static_dir)), name="assets")
app.mount("/output", StaticFiles(directory=str(settings.output_dir)), name="output")

app.include_router(auth_router)
app.include_router(proposal_files.router)
app.include_router(pages.router)
app.include_router(agenda.router)
app.include_router(clients.router)
app.include_router(users.router)
app.include_router(proposals.router)
app.include_router(imports.router)
app.include_router(board.router)
app.include_router(services.router)
app.include_router(financeiro.router)
app.include_router(email_review.router)
app.include_router(assistant.router)
app.include_router(promotions.router)
app.include_router(whatsapp_webhook.router)
app.include_router(crm_import_router)
app.include_router(crm_router)
