import asyncio
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI, Request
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
    workspaces,
)
from app.auth import _decode_local_token
from app.config import settings
from app.db import pool
from app.logging_utils import configure_logging
from app.services.runtime_mode import default_mode_from_env, get_runtime_mode
from app.services.sheets import get_last_analysis_metrics
from app.services.workspaces import (
    bind_workspace,
    current_workspace_email,
    extract_sheet_id,
    get_workspace,
    normalize_email,
    primary_owner_email,
    sheet_url_for_id,
    workspace_setting,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    await pool.open()
    sync_task: asyncio.Task | None = None
    if os.getenv("SMARTLEAD_ENABLE_INAPP_SYNC", "").lower() in ("1", "true", "yes"):
        from app.services.sheet_verification import ensure_daily_rollover_if_due
        from app.services.sheets import sync_google_sheet_bidirectional
        from app.services.workspaces import list_workspace_rows, workspace_setting

        async def _inapp_sync_loop() -> None:
            await asyncio.sleep(1.5)
            while True:
                try:
                    if pool.is_open:
                        async with pool.connection() as conn:
                            for ws in await list_workspace_rows(conn):
                                with bind_workspace(ws["email"], ws):
                                    await ensure_daily_rollover_if_due(conn)
                                    if workspace_setting("google_sheet_auto_sync_enabled", True) and str(workspace_setting("google_sheet_id", "") or "").strip():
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


@app.middleware("http")
async def _bind_request_workspace(request: Request, call_next):
    target_email = primary_owner_email()
    ws_row = None
    auth_hdr = request.headers.get("authorization") or ""
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr.split(" ", 1)[1].strip()
        payload = _decode_local_token(tok)
        if payload and payload.get("sub"):
            target_email = normalize_email(payload["sub"]) or target_email
    if pool.is_open:
        try:
            async with pool.connection() as conn:
                ws_row = await get_workspace(conn, target_email)
        except Exception:
            ws_row = None
    with bind_workspace(target_email, ws_row):
        return await call_next(request)


app.include_router(webhooks.router)
app.include_router(auth.router)
app.include_router(workspaces.router)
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
    sheet_id = extract_sheet_id(str(workspace_setting("google_sheet_id", "") or ""))
    wa_num = str(workspace_setting("wa_business_number", "") or "")
    ws_email = current_workspace_email()
    sheet_auto = bool(workspace_setting("google_sheet_auto_sync_enabled", True))
    sheet_int = max(5, min(30, int(workspace_setting("google_sheet_sync_interval_seconds", 15) or 15)))
    dash_int = max(2, min(30, int(workspace_setting("dashboard_refresh_seconds", 2) or 2)))
    return {
        "status": "ok" if db_status in ("ok", "unconfigured") else "degraded",
        "db": db_status,
        "db_backend": pool.dialect if pool.is_open else "none",
        "workspace_email": ws_email,
        "wa_business_number": wa_num,
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
        "local_demo_mode": settings.local_demo_mode,
        "supabase_auth_enabled": settings.supabase_auth_enabled,
        "google_sheet_configured": bool(sheet_id),
        "google_sheet_id": sheet_id,
        "google_sheet_url": sheet_url_for_id(sheet_id),
        "google_sheet_auto_sync_enabled": sheet_auto,
        "google_sheet_sync_interval_seconds": sheet_int,
        "dashboard_refresh_seconds": dash_int,
        "analysis_debounce_seconds": settings.analysis_debounce_seconds,
        "last_analysis_metrics": last_analysis,
        "excel_sync_enabled": bool(settings.excel_sync_enabled),
        "excel_configured": settings.excel_configured,
        "whatsapp_provider": settings.active_whatsapp_provider,
        "openwa_configured": bool(workspace_setting("openwa_api_key", "")),
        "whapi_configured": bool(settings.whapi_api_token),
        "model": settings.gemini_model,
    }
