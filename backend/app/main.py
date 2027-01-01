from contextlib import asynccontextmanager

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
    webhooks,
)
from app.config import settings
from app.db import pool
from app.logging_utils import configure_logging
from app.services.runtime_mode import default_mode_from_env, get_runtime_mode


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(settings.log_level)
    await pool.open()
    try:
        yield
    finally:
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


@app.get("/health", tags=["system"])
async def health() -> dict:
    db_status = "unconfigured"
    mode, observe_only, auto_send = default_mode_from_env()
    if pool.is_open:
        try:
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT 1")
                mode, observe_only, auto_send = await get_runtime_mode(conn)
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
        "excel_configured": settings.excel_configured,
        "whatsapp_provider": settings.active_whatsapp_provider,
        "whapi_configured": bool(settings.whapi_api_token),
        "model": settings.gemini_model,
    }
