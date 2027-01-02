"""FreeModel workflow backend integration routes (`w0my9y5851b07p4pul`)."""

import hmac
import logging
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from app.auth import require_owner
from app.config import settings
from app.db import pool
from app.schemas import ApproveDraftRequest
from app.services.env_sync import persist_env_updates
from app.services.freemodel import (
    FreeModelCloudError,
    execute_inbound_workflow,
    extract_graph_summary,
    load_blueprint,
    resolve_approval_branch,
    run_waiting_leads_digest,
)
from app.services.openwa import OpenWAError
from app.services.whapi import WhapiError
from app.services.ycloud import YCloudError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/freemodel", tags=["freemodel"])


class FreeModelRunRequest(BaseModel):
    from_phone: str = Field(..., alias="from", min_length=5, max_length=40)
    name: str = Field(default="WhatsApp customer", max_length=160)
    text: str = Field(..., min_length=1, max_length=4000)
    raw_type: str = Field(default="text", alias="type")
    message_id: str | None = None

    model_config = {"populate_by_name": True}


class FreeModelConfigureRequest(BaseModel):
    execution_mode: Literal["native", "cloud", "hybrid"] = "native"
    workflow_id: str = Field(default="w0my9y5851b07p4pul", min_length=6, max_length=80)
    base_url: str = Field(default="https://hooks.freemodel.in/v1", min_length=10, max_length=300)
    api_key: str = Field(default="", max_length=400)


class DailyDigestRequest(BaseModel):
    older_than_hours: int = Field(default=0, ge=0, le=720)


def _require_owner_or_freemodel_key(authorization: str | None = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if settings.freemodel_api_key and hmac.compare_digest(token, settings.freemodel_api_key):
        return "freemodel_webhook"
    try:
        payload = require_owner(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
        return str(payload.get("sub") or "owner")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials") from exc


@router.get("/status", dependencies=[Depends(require_owner)])
async def freemodel_status() -> dict[str, Any]:
    bp = load_blueprint()
    summary = extract_graph_summary(bp)
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) AS cnt FROM drafts WHERE status = 'pending'")
            pending_cnt = int(((await cur.fetchone()) or {}).get("cnt") or 0)
            await cur.execute("SELECT COUNT(*) AS cnt FROM leads WHERE source = 'freemodel'")
            fm_leads = int(((await cur.fetchone()) or {}).get("cnt") or 0)
            await cur.execute(
                """
                SELECT id, received_at, raw
                FROM events
                WHERE type = 'freemodel.inbound.run'
                ORDER BY received_at DESC LIMIT 8
                """
            )
            recent_runs = await cur.fetchall()
            await cur.execute(
                """
                SELECT d.id, d.contact_id, c.name AS contact_name, c.phone,
                       d.text, d.intent, d.status, d.created_at,
                       l.score, l.urgency, l.insight_summary
                FROM drafts d
                JOIN contacts c ON c.id = d.contact_id
                LEFT JOIN leads l ON l.contact_id = c.id
                WHERE d.status = 'pending'
                ORDER BY d.created_at DESC LIMIT 20
                """
            )
            pending_approvals = await cur.fetchall()

    return {
        "execution_mode": settings.freemodel_execution_mode,
        "workflow_id": settings.freemodel_workflow_id,
        "base_url": settings.freemodel_base_url,
        "api_key_configured": bool(settings.freemodel_api_key),
        "cloud_ready": bool(settings.freemodel_api_key and settings.freemodel_workflow_id),
        "graph": summary,
        "pending_approvals_count": pending_cnt,
        "freemodel_leads_count": fm_leads,
        "pending_approvals": pending_approvals,
        "recent_runs": recent_runs,
    }


@router.post("/configure", dependencies=[Depends(require_owner)])
async def configure_freemodel(payload: FreeModelConfigureRequest) -> dict[str, Any]:
    updates = {
        "FREEMODEL_EXECUTION_MODE": payload.execution_mode,
        "FREEMODEL_WORKFLOW_ID": payload.workflow_id.strip(),
        "FREEMODEL_BASE_URL": payload.base_url.strip().rstrip("/"),
    }
    if payload.api_key.strip():
        updates["FREEMODEL_API_KEY"] = payload.api_key.strip()
    written = persist_env_updates(updates)
    return {
        "status": "updated",
        "execution_mode": settings.freemodel_execution_mode,
        "workflow_id": settings.freemodel_workflow_id,
        "base_url": settings.freemodel_base_url,
        "api_key_configured": bool(settings.freemodel_api_key),
        "updated_files": written,
    }


@router.post("/run", dependencies=[Depends(require_owner)])
async def run_freemodel_from_website(payload: FreeModelRunRequest) -> dict[str, Any]:
    """Run the WhatsApp lead pipeline workflow (`n1 -> n7`) from the website UI/API."""
    try:
        async with pool.connection() as conn:
            result = await execute_inbound_workflow(
                conn,
                from_phone=payload.from_phone,
                name=payload.name,
                text=payload.text,
                raw_type=payload.raw_type,
                external_wamid=payload.message_id,
            )
            await conn.commit()
        return {"status": "ok", **result}
    except FreeModelCloudError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/webhook")
async def freemodel_webhook_trigger(
    payload: FreeModelRunRequest,
    _actor: str = Depends(_require_owner_or_freemodel_key),
) -> dict[str, Any]:
    """External webhook endpoint accepting `{from, name, text, type, message_id}`."""
    try:
        async with pool.connection() as conn:
            result = await execute_inbound_workflow(
                conn,
                from_phone=payload.from_phone,
                name=payload.name,
                text=payload.text,
                raw_type=payload.raw_type,
                external_wamid=payload.message_id,
            )
            await conn.commit()
        return {"status": "ok", **result}
    except FreeModelCloudError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/approve/{draft_id}", dependencies=[Depends(require_owner)])
async def approve_freemodel_reply(
    draft_id: str,
    payload: ApproveDraftRequest | None = None,
) -> dict[str, Any]:
    try:
        async with pool.connection() as conn:
            res = await resolve_approval_branch(
                conn,
                draft_id=draft_id,
                approve=True,
                edited_reply=payload.edited_text if payload else None,
            )
            await conn.commit()
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, YCloudError, WhapiError, OpenWAError, httpx.HTTPStatusError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/reject/{draft_id}", dependencies=[Depends(require_owner)])
async def reject_freemodel_reply(draft_id: str) -> dict[str, Any]:
    try:
        async with pool.connection() as conn:
            res = await resolve_approval_branch(conn, draft_id=draft_id, approve=False)
            await conn.commit()
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/daily-digest", dependencies=[Depends(require_owner)])
async def trigger_freemodel_daily_digest(payload: DailyDigestRequest | None = None) -> dict[str, Any]:
    req = payload or DailyDigestRequest()
    async with pool.connection() as conn:
        return await run_waiting_leads_digest(conn, older_than_hours=req.older_than_hours)


@router.get("/fixed-export", dependencies=[Depends(require_owner)])
async def download_fixed_workflow_json() -> JSONResponse:
    """Return the repaired `whatsapp-lead-pipeline.json` ready for re-import into FreeModel."""
    bp = load_blueprint()
    return JSONResponse(
        content=bp,
        headers={"Content-Disposition": 'attachment; filename="whatsapp-lead-pipeline.fixed.json"'},
    )
