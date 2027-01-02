import asyncio
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    analytics,
    auth,
    automation,
    chats,
    drafts,
    excel,
    freemodel,
    knowledge,
    leads,
    sheets,
    webhooks,
)
from app.config import settings
from app.db import pool
from app.logging_utils import configure_logging
from app.services.runtime_mode import default_mode_from_env, get_runtime_mode
from app.services.sheets import get_last_analysis_metrics


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    await pool.open()
    sync_task: asyncio.Task | None = None
    if os.getenv("SMARTLEAD_ENABLE_INAPP_SYNC", "").lower() in ("1", "true", "yes"):
        from app.services.sheet_verification import ensure_daily_rollover_if_due
        from app.services.sheets import sync_google_sheet_bidirectional

        async def _inapp_sync_loop() -> None:
            await asyncio.sleep(1.5)
            while True:
                try:
                    if pool.is_open:
                        async with pool.connection() as conn:
                            await ensure_daily_rollover_if_due(conn)
                            if settings.google_sheet_auto_sync_enabled and settings.google_sheet_id.strip():
                                await sync_google_sheet_bidirectional(conn, force_push=False, pull_edits=True)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                await asyncio.sleep(float(settings.effective_sheet_sync_interval))

        sync_task = asyncio.create_task(_inapp_sync_loop())
    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass
        await pool.close()


app = FastAPI(
    title="WA-SmartLead AI API",
    description="Hybrid WhatsApp sales & lead automation backend for O-Mission Crafting",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=r"https://.*\.streamlit\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(webhooks.router)
app.include_router(auth.router)
app.include_router(analytics.router)
app.include_router(automation.router)
app.include_router(chats.router)
app.include_router(drafts.router)
app.include_router(leads.router)
app.include_router(knowledge.router)
app.include_router(freemodel.router)
app.include_router(excel.router)
app.include_router(sheets.router)


@app.get("/health", tags=["system"])
async def health() -> dict:
    db_status = "unconfigured"
    mode, observe_only, auto_send = default_mode_from_env()
    last_analysis: dict = {}
    if pool.is_open:
        try:
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT 1")
                mode, observe_only, auto_send = await get_runtime_mode(conn)
                last_analysis = await get_last_analysis_metrics(conn)
            db_status = "ok"
        except Exception:
            db_status = "error"
    return {
        "status": "ok" if db_status in ("ok", "unconfigured") else "degraded",
        "db": db_status,
        "db_backend": pool.dialect if pool.is_open else "none",
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
        "local_demo_mode": settings.local_demo_mode,
        "supabase_auth_enabled": settings.supabase_auth_enabled,
        "google_sheet_configured": bool(settings.google_sheet_id.strip()),
        "google_sheet_id": settings.google_sheet_id.strip(),
        "google_sheet_url": settings.google_sheet_url,
        "google_sheet_auto_sync_enabled": bool(settings.google_sheet_auto_sync_enabled),
        "google_sheet_sync_interval_seconds": settings.effective_sheet_sync_interval,
        "dashboard_refresh_seconds": settings.effective_dashboard_refresh_seconds,
        "analysis_debounce_seconds": settings.analysis_debounce_seconds,
        "last_analysis_metrics": last_analysis,
        "excel_sync_enabled": bool(settings.excel_sync_enabled),
        "excel_configured": settings.excel_configured,
        "whatsapp_provider": settings.active_whatsapp_provider,
        "openwa_configured": bool(settings.openwa_api_key),
        "whapi_configured": bool(settings.whapi_api_token),
        "model": settings.gemini_model,
    }
