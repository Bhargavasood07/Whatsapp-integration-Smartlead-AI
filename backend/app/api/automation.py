import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.webhooks import _enqueue_event, _normalize_whapi_message
from app.api.webhooks import valid as valid_ycloud_signature
from app.auth import require_owner
from app.config import settings
from app.db import pool
from app.services.env_sync import persist_env_updates
from app.services.runtime_mode import (
    default_mode_from_env,
    get_runtime_mode,
    set_runtime_mode,
)
from app.services.sheets import sync_leads_to_sheet
from app.services.takeover import is_within_customer_window
from app.services.whapi import (
    WhapiClient,
    WhapiError,
    extract_phone_from_whapi,
    get_whatsapp_client,
    normalize_whapi_recipient,
)
from app.services.ycloud import REQUIRED_COEXISTENCE_EVENTS, YCloudClient, YCloudError
from app.workers.history_import import _extract_body, _parse_ts, _upsert_contact
from app.workers.message_worker import (
    _handle_inbound,
    _process_analyze_marketing,
    _process_generate_reply,
    _process_send_message,
    dispatch_job,
)

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/automation",
    tags=["automation"],
    dependencies=[Depends(require_owner)],
)


class AutomationModeRequest(BaseModel):
    mode: Literal["observe", "draft", "hybrid"]


class SendWhatsAppRequest(BaseModel):
    contact_id: str
    message: str = Field(..., min_length=1, max_length=4096)
    use_template_if_outside_window: bool = True
    template_name: str = "omission_followup_v1"
    template_language: str = "en"


class SimulateInboundRequest(BaseModel):
    phone: str = Field(..., min_length=6, max_length=32)
    name: str = "WhatsApp Customer"
    text: str = Field(..., min_length=1, max_length=4096)


class ConnectYCloudRequest(BaseModel):
    ycloud_api_key: str = Field(..., min_length=6, max_length=300)
    public_base_url: str = Field(..., min_length=8, max_length=500)
    wa_business_number: str = Field("", max_length=32)
    webhook_secret: str = Field("", max_length=256)
    gemini_api_key: str = Field("", max_length=300)


class ConfigureMetaRequest(BaseModel):
    verify_token: str = Field(..., min_length=4, max_length=200)
    app_secret: str = Field(..., min_length=6, max_length=200)
    gemini_api_key: str = Field("", max_length=300)


class ConnectWhapiRequest(BaseModel):
    whapi_api_token: str = Field(..., min_length=6, max_length=400)
    public_base_url: str = Field("", max_length=500)
    webhook_route: Literal["n8n", "direct"] = "n8n"
    whapi_webhook_secret: str = Field("", max_length=256)
    wa_business_number: str = Field("", max_length=32)
    gemini_api_key: str = Field("", max_length=300)
    google_sheet_id: str = Field("", max_length=200)


class FetchWhapiHistoryRequest(BaseModel):
    chat_phone: str = Field("", max_length=32)
    chat_limit: int = Field(10, ge=1, le=100)
    messages_per_chat: int = Field(50, ge=1, le=500)
    analyze: bool = True


class ConfigureSingleUserRequest(BaseModel):
    single_user_lock_enabled: bool = False
    target_lead_phone: str = Field("", max_length=32)
    target_lead_name: str = Field("", max_length=120)
    manual_chat_only: bool = True
    analysis_debounce_seconds: int = Field(30, ge=0, le=600)


class TestWebhookRoundtripRequest(BaseModel):
    phone: str = Field("+919999000111", min_length=6, max_length=32)
    name: str = Field("Webhook Agent Check", min_length=1, max_length=120)
    text: str = Field(
        "Hi! Looking for 40 custom wedding hampers for next Friday. Please share price.",
        min_length=1,
        max_length=2000,
    )
    event_type: Literal[
        "whatsapp.inbound_message.received",
        "whatsapp.smb.message.echoes",
    ] = "whatsapp.inbound_message.received"
    provider: Literal["ycloud", "whapi"] = "ycloud"


def _pick_business_number(phone_items: list[dict[str, Any]], explicit_number: str) -> str:
    if explicit_number.strip():
        return explicit_number.strip()
    for item in phone_items:
        candidate = (
            item.get("phoneNumber")
            or item.get("displayPhoneNumber")
            or item.get("phone")
            or ""
        )
        if candidate:
            return str(candidate).strip()
    return ""


async def _check_public_health(public_base_url: str) -> bool:
    target = f"{public_base_url.rstrip('/')}/health"
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(target)
        return resp.status_code == 200 and resp.json().get("status") == "ok"
    except Exception:
        return False


async def _claim_and_run_pending_jobs(conn: Any, limit: int = 10) -> int:
    """Atomically claim pending pipeline jobs and execute them via message_worker."""
    ran = 0
    for _ in range(limit):
        async with conn.cursor() as cur:
            if pool.dialect == "sqlite":
                await cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'running', attempts = attempts + 1, locked_at = NOW()
                    WHERE id = (
                        SELECT id FROM jobs
                        WHERE status = 'pending' AND attempts < max_attempts
                        ORDER BY id ASC
                        LIMIT 1
                    )
                    RETURNING id, type, payload, attempts, max_attempts
                    """
                )
            else:
                await cur.execute(
                    """
                    WITH next_job AS (
                        SELECT id FROM jobs
                        WHERE status = 'pending' AND attempts < max_attempts
                        ORDER BY id ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    UPDATE jobs j
                    SET status = 'running', attempts = j.attempts + 1, locked_at = NOW()
                    FROM next_job
                    WHERE j.id = next_job.id
                    RETURNING j.id, j.type, j.payload, j.attempts, j.max_attempts
                    """
                )
            job = await cur.fetchone()
        if not job:
            break
        await dispatch_job(conn, job)
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE jobs SET status = 'done', last_error = NULL WHERE id = %s",
                (job["id"],),
            )
        ran += 1
    return ran


@router.get("/status")
async def automation_status() -> dict:
    async with pool.connection() as conn:
        mode, observe_only, auto_send = await get_runtime_mode(conn)
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    m.id, m.wamid, m.contact_id, c.name AS contact_name, c.phone,
                    m.body, m.source, m.delivery_status, m.sent_at
                FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                WHERE m.direction = 'outbound'
                ORDER BY m.sent_at DESC
                LIMIT 20
                """
            )
            outbound_messages = await cur.fetchall()

            await cur.execute(
                """
                SELECT
                    d.id, d.contact_id, c.name AS contact_name, c.phone,
                    m.body AS customer_message, l.score AS lead_score,
                    d.text, d.intent, d.confidence, d.action, d.status, d.created_at
                FROM drafts d
                JOIN contacts c ON c.id = d.contact_id
                LEFT JOIN messages m ON m.id = d.message_id
                LEFT JOIN leads l ON l.contact_id = c.id
                ORDER BY d.created_at DESC
                LIMIT 20
                """
            )
            recent_drafts = await cur.fetchall()

            await cur.execute("SELECT COUNT(*) AS cnt FROM events")
            ev_row = await cur.fetchone()
            total_events = int((ev_row or {}).get("cnt") or 0)

    return {
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
        "auto_send_threshold": settings.auto_send_threshold,
        "local_demo_mode": settings.local_demo_mode,
        "ycloud_configured": bool(settings.ycloud_api_key and settings.wa_business_number),
        "ycloud_webhook_configured": bool(settings.ycloud_webhook_secret),
        "meta_verify_configured": bool(settings.whatsapp_verify_token),
        "meta_secret_configured": bool(settings.whatsapp_app_secret),
        "gemini_configured": bool(settings.gemini_api_key),
        "wa_business_number": settings.wa_business_number,
        "db_backend": pool.dialect,
        "total_events_received": total_events,
        "outbound_messages": outbound_messages,
        "recent_drafts": recent_drafts,
    }


@router.post("/mode")
async def set_automation_mode(payload: AutomationModeRequest) -> dict:
    if pool.is_open:
        async with pool.connection() as conn:
            mode, observe_only, auto_send = await set_runtime_mode(conn, payload.mode)
            await conn.commit()
    else:
        settings.observe_only_mode = payload.mode == "observe"
        settings.auto_send_enabled = payload.mode == "hybrid"
        mode, observe_only, auto_send = default_mode_from_env()

    return {
        "status": "updated",
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
    }


@router.post("/send-whatsapp")
async def send_whatsapp_message(payload: SendWhatsAppRequest) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, phone, name, opted_out, last_inbound_at
                FROM contacts
                WHERE id = %s
                """,
                (payload.contact_id,),
            )
            contact = await cur.fetchone()
            if not contact:
                raise HTTPException(status_code=404, detail="Contact not found")
            if contact["opted_out"]:
                raise HTTPException(
                    status_code=409,
                    detail="Contact opted out (STOP); automated/template messages are blocked.",
                )

    in_window = is_within_customer_window(contact["last_inbound_at"])
    client = get_whatsapp_client()
    idem_key = f"manual:{uuid.uuid4().hex[:12]}"

    try:
        if in_window:
            result = await client.send_text(
                to_phone=contact["phone"],
                body=payload.message,
                external_id=idem_key,
            )
            send_type = "text"
        elif payload.use_template_if_outside_window:
            result = await client.send_template(
                to_phone=contact["phone"],
                template_name=payload.template_name,
                language_code=payload.template_language,
                components=[
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": payload.message[:1000]}],
                    }
                ],
                external_id=idem_key,
            )
            send_type = "template"
        else:
            raise HTTPException(
                status_code=409,
                detail="Outside 24h customer service window; enable approved template sending.",
            )
    except (YCloudError, WhapiError) as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    wamid = result.get("wamid") or result.get("id")
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, delivery_status, sent_at)
                VALUES (%s, %s, 'outbound', 'live', %s, %s, 'sent', NOW())
                ON CONFLICT (wamid) DO NOTHING
                """,
                (wamid, str(contact["id"]), payload.message, send_type),
            )
            await cur.execute(
                """
                INSERT INTO leads (contact_id, source, message_count, outbound_count, last_interaction_at)
                VALUES (%s, 'whatsapp', 1, 1, NOW())
                ON CONFLICT (contact_id) DO UPDATE SET
                    message_count = leads.message_count + 1,
                    outbound_count = leads.outbound_count + 1,
                    last_interaction_at = NOW(),
                    updated_at = NOW()
                """,
                (str(contact["id"]),),
            )
            await cur.execute(
                """
                INSERT INTO auto_reply_log (contact_id, idempotency_key, provider_wamid)
                VALUES (%s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (str(contact["id"]), idem_key, wamid),
            )
        await conn.commit()

    return {
        "status": "sent",
        "send_type": send_type,
        "in_window": in_window,
        "provider_wamid": wamid,
        "demo": bool(result.get("demo", False)),
    }


@router.post("/simulate-inbound")
async def simulate_inbound_and_automate(payload: SimulateInboundRequest) -> dict:
    """Runs the full inbound -> AI analysis -> WhatsApp automation pipeline synchronously."""
    wamid = f"wamid.sim.{uuid.uuid4().hex[:10]}"
    raw_event = {
        "id": f"evt_sim_{uuid.uuid4().hex[:10]}",
        "type": "whatsapp.inbound_message.received",
        "whatsappInboundMessage": {
            "id": wamid,
            "from": payload.phone.strip(),
            "customerProfile": {"name": payload.name.strip()},
            "type": "text",
            "text": {"body": payload.text.strip()},
        },
    }

    auto_sent = False
    async with pool.connection() as conn:
        mode, observe_only, auto_send = await get_runtime_mode(conn)
        await _handle_inbound(conn, raw_event)
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, payload FROM jobs WHERE type = 'analyze_marketing' AND status = 'pending' ORDER BY id DESC LIMIT 1"
            )
            analysis_job = await cur.fetchone()
            if analysis_job:
                await _process_analyze_marketing(conn, analysis_job["payload"])
                await cur.execute("UPDATE jobs SET status = 'done' WHERE id = %s", (analysis_job["id"],))

            await cur.execute(
                """
                SELECT j.id, j.payload
                FROM jobs j
                WHERE j.type = 'generate_reply' AND j.status = 'pending'
                ORDER BY j.id DESC LIMIT 1
                """
            )
            job = await cur.fetchone()
            if job:
                await _process_generate_reply(conn, job["payload"])
                await cur.execute("UPDATE jobs SET status = 'done' WHERE id = %s", (job["id"],))

            # If _process_generate_reply queued a send_message job, dispatch it immediately
            await cur.execute(
                """
                SELECT j.id, j.payload
                FROM jobs j
                WHERE j.type = 'send_message' AND j.status = 'pending'
                ORDER BY j.id DESC LIMIT 1
                """
            )
            send_job = await cur.fetchone()
            if send_job:
                await _process_send_message(conn, send_job["payload"])
                await cur.execute("UPDATE jobs SET status = 'done' WHERE id = %s", (send_job["id"],))
                auto_sent = True
        await conn.commit()

    return {
        "status": "processed",
        "wamid": wamid,
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
        "auto_sent": auto_sent,
    }


@router.get("/agent-status")
async def get_agent_status() -> dict[str, Any]:
    async with pool.connection() as conn:
        mode, observe_only, auto_send = await get_runtime_mode(conn)
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT COUNT(*) AS cnt, MAX(received_at) AS last_received_at FROM events"
            )
            ev_row = await cur.fetchone() or {}

            await cur.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status")
            job_rows = await cur.fetchall()
            job_counts = {str(r["status"]): int(r["cnt"] or 0) for r in job_rows}

            await cur.execute(
                "SELECT id, type, last_error, updated_at FROM jobs WHERE status = 'failed' ORDER BY id DESC LIMIT 3"
            )
            failed_jobs = await cur.fetchall()

            await cur.execute("SELECT source, COUNT(*) AS cnt FROM messages GROUP BY source")
            src_rows = await cur.fetchall()
            msg_by_source = {str(r["source"]): int(r["cnt"] or 0) for r in src_rows}

            await cur.execute("SELECT COUNT(*) AS cnt FROM leads")
            lead_row = await cur.fetchone() or {}

            await cur.execute(
                "SELECT id, type, received_at FROM events ORDER BY received_at DESC LIMIT 10"
            )
            recent_events = await cur.fetchall()

    return {
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
        "ycloud_configured": bool(settings.ycloud_api_key and settings.wa_business_number),
        "ycloud_api_key_set": bool(settings.ycloud_api_key),
        "ycloud_webhook_configured": bool(settings.ycloud_webhook_secret),
        "whapi_configured": bool(settings.whapi_api_token),
        "whapi_webhook_secret_configured": bool(settings.whapi_webhook_secret),
        "active_whatsapp_provider": settings.active_whatsapp_provider,
        "meta_verify_configured": bool(settings.whatsapp_verify_token),
        "meta_secret_configured": bool(settings.whatsapp_app_secret),
        "gemini_configured": bool(settings.gemini_api_key),
        "google_sheet_configured": bool(settings.google_sheet_id),
        "n8n_base_url": settings.n8n_base_url,
        "wa_business_number": settings.wa_business_number,
        "single_user_lock_enabled": bool(settings.single_user_lock_enabled),
        "target_lead_phone": settings.target_lead_phone,
        "target_lead_name": settings.target_lead_name,
        "manual_chat_only": bool(settings.manual_chat_only),
        "analysis_debounce_seconds": settings.analysis_debounce_seconds,
        "local_demo_mode": settings.local_demo_mode,
        "db_backend": pool.dialect,
        "total_events_received": int(ev_row.get("cnt") or 0),
        "last_event_at": ev_row.get("last_received_at"),
        "jobs": {
            "pending": job_counts.get("pending", 0),
            "running": job_counts.get("running", 0),
            "done": job_counts.get("done", 0),
            "failed": job_counts.get("failed", 0),
            "recent_failures": failed_jobs,
        },
        "messages_by_source": {
            "live": msg_by_source.get("live", 0),
            "history": msg_by_source.get("history", 0),
            "echo": msg_by_source.get("echo", 0),
            "export": msg_by_source.get("export", 0),
            "total": sum(msg_by_source.values()),
        },
        "total_leads": int(lead_row.get("cnt") or 0),
        "required_events": list(REQUIRED_COEXISTENCE_EVENTS),
        "recent_events": recent_events,
    }


@router.post("/connect-ycloud")
async def connect_ycloud_agent(payload: ConnectYCloudRequest) -> dict[str, Any]:
    """Automate YCloud API verification, business number discovery, and coexistence webhook setup."""
    base_url = payload.public_base_url.strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise HTTPException(
            status_code=422,
            detail="Public HTTPS URL must start with https:// (required by WhatsApp Cloud & YCloud).",
        )

    webhook_url = f"{base_url}/webhooks/ycloud"
    client = YCloudClient(
        api_key=payload.ycloud_api_key.strip(),
        business_number=payload.wa_business_number.strip(),
    )

    try:
        phone_numbers = await client.list_phone_numbers()
        endpoint = await client.register_webhook_endpoint(webhook_url)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"YCloud rejected the API request: {exc}",
        ) from exc
    except YCloudError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    detected_number = _pick_business_number(phone_numbers, payload.wa_business_number)
    resolved_secret = (
        payload.webhook_secret.strip()
        or str(endpoint.get("secret") or "").strip()
    )

    env_updates: dict[str, str] = {"YCLOUD_API_KEY": payload.ycloud_api_key.strip()}
    if detected_number:
        env_updates["WA_BUSINESS_NUMBER"] = detected_number
    if resolved_secret:
        env_updates["YCLOUD_WEBHOOK_SECRET"] = resolved_secret
    if payload.gemini_api_key.strip():
        env_updates["GEMINI_API_KEY"] = payload.gemini_api_key.strip()

    written_files = persist_env_updates(env_updates)
    public_health_ok = await _check_public_health(base_url)

    already_existed = bool(endpoint.get("already_existed", False))
    secret_saved = bool(resolved_secret or settings.ycloud_webhook_secret)
    if already_existed and not secret_saved:
        next_step = (
            "Webhook already existed on YCloud so YCloud masked the old signing secret. "
            "Paste your existing whsec_... secret into the form (or delete the old webhook in YCloud and click Connect again), "
            "then scan the Coexistence QR code on your WhatsApp Business phone and enable 'Share chats'."
        )
    else:
        next_step = (
            "Webhook & credentials saved. Now open YCloud -> WhatsApp -> Connect Phone -> "
            "Coexistence, scan the QR code from your WhatsApp Business phone app, and choose 'Share chats'."
        )

    return {
        "status": "connected",
        "wa_business_number": detected_number,
        "detected_phone_numbers": phone_numbers,
        "webhook_url": webhook_url,
        "webhook_endpoint_id": endpoint.get("id"),
        "webhook_events": endpoint.get("enabledEvents") or list(REQUIRED_COEXISTENCE_EVENTS),
        "already_existed": already_existed,
        "webhook_secret_saved": secret_saved,
        "public_health_reachable": public_health_ok,
        "updated_files": written_files,
        "next_step": next_step,
    }


@router.post("/configure-meta")
async def configure_meta_webhook(payload: ConfigureMetaRequest) -> dict[str, Any]:
    """Save direct Meta WhatsApp Cloud API verification token & app secret cleanly."""
    env_updates: dict[str, str] = {
        "WHATSAPP_VERIFY_TOKEN": payload.verify_token.strip(),
        "WHATSAPP_APP_SECRET": payload.app_secret.strip(),
    }
    if payload.gemini_api_key.strip():
        env_updates["GEMINI_API_KEY"] = payload.gemini_api_key.strip()

    written_files = persist_env_updates(env_updates)
    return {
        "status": "configured",
        "meta_verify_configured": True,
        "meta_secret_configured": True,
        "gemini_configured": bool(settings.gemini_api_key),
        "callback_path": "/webhooks/whatsapp",
        "updated_files": written_files,
    }


@router.post("/connect-whapi")
async def connect_whapi_agent(payload: ConnectWhapiRequest) -> dict[str, Any]:
    """Verify Whapi.Cloud channel token, optionally register webhook, and persist credentials."""
    token = payload.whapi_api_token.strip()
    client = WhapiClient(api_token=token)
    try:
        health = await client.get_health()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=400, detail=f"Whapi.Cloud rejected token: {exc}") from exc
    except WhapiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    user_info = health.get("user") if isinstance(health.get("user"), dict) else {}
    detected_raw = str(
        user_info.get("id")
        or health.get("phone")
        or payload.wa_business_number
        or ""
    ).strip()
    detected_number = extract_phone_from_whapi(detected_raw) if detected_raw else ""

    webhook_url = ""
    webhook_result: dict[str, Any] = {}
    base_url = payload.public_base_url.strip().rstrip("/")
    if base_url:
        if not base_url.startswith("https://"):
            raise HTTPException(
                status_code=422,
                detail="Public HTTPS URL must start with https:// (required by Whapi.Cloud).",
            )
        if payload.webhook_route == "n8n":
            webhook_url = f"{base_url}/webhook/whapi-lead-qualifier"
        else:
            webhook_url = f"{base_url}/webhooks/whapi"
            if payload.whapi_webhook_secret.strip():
                webhook_url = f"{webhook_url}?secret={payload.whapi_webhook_secret.strip()}"
        try:
            webhook_result = await client.register_webhook_endpoint(webhook_url)
        except httpx.HTTPStatusError as exc:
            raise HTTPException(status_code=400, detail=f"Whapi webhook registration failed: {exc}") from exc
        except WhapiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    env_updates: dict[str, str] = {
        "WHAPI_API_TOKEN": token,
        "WHATSAPP_PROVIDER": "whapi",
    }
    if detected_number:
        env_updates["WA_BUSINESS_NUMBER"] = detected_number
    if payload.whapi_webhook_secret.strip():
        env_updates["WHAPI_WEBHOOK_SECRET"] = payload.whapi_webhook_secret.strip()
    if payload.gemini_api_key.strip():
        env_updates["GEMINI_API_KEY"] = payload.gemini_api_key.strip()
    if payload.google_sheet_id.strip():
        env_updates["GOOGLE_SHEET_ID"] = payload.google_sheet_id.strip()

    written_files = persist_env_updates(env_updates)
    channel_status = (
        (health.get("status") or {}).get("text")
        if isinstance(health.get("status"), dict)
        else health.get("status")
    )
    return {
        "status": "connected",
        "provider": "whapi",
        "channel_status": str(channel_status or "connected"),
        "wa_business_number": detected_number,
        "webhook_url": webhook_url,
        "webhook_route": payload.webhook_route,
        "already_existed": bool(webhook_result.get("already_existed", False)),
        "updated_files": written_files,
        "next_step": (
            "Whapi.Cloud token saved and webhook registered. "
            "Make sure your n8n workflow 'Whapi.Cloud Lead Qualification & SmartLead Sync' is Active at http://localhost:5678."
            if payload.webhook_route == "n8n"
            else "Whapi.Cloud token saved and pointed directly to SmartLead /webhooks/whapi."
        ),
    }


@router.post("/test-webhook-roundtrip")
async def test_webhook_roundtrip(
    payload: TestWebhookRoundtripRequest | None = None,
) -> dict[str, Any]:
    """Run an end-to-end signed webhook -> queue -> AI worker -> dashboard self-test."""
    req = payload or TestWebhookRoundtripRequest()
    event_id = f"evt_selftest_{uuid.uuid4().hex[:10]}"
    wamid = f"wamid.selftest.{uuid.uuid4().hex[:10]}"
    sig_verified = True
    used_ephemeral = not bool(settings.ycloud_webhook_secret)

    if req.provider == "whapi":
        digits = "".join(ch for ch in req.phone if ch.isdigit())
        whapi_msg = {
            "id": wamid,
            "from_me": req.event_type == "whatsapp.smb.message.echoes",
            "type": "text",
            "chat_id": f"{digits}@s.whatsapp.net" if digits else req.phone.strip(),
            "from": digits or req.phone.strip(),
            "from_name": req.name.strip(),
            "timestamp": int(time.time()),
            "text": {"body": req.text.strip()},
        }
        normalized = _normalize_whapi_message(whapi_msg)
        if not normalized:
            raise HTTPException(status_code=400, detail="Invalid Whapi test phone payload.")
        event_id = str(normalized["id"])
        raw_payload = json.dumps(normalized)
        used_ephemeral = False
    else:
        if req.event_type == "whatsapp.smb.message.echoes":
            raw_event: dict[str, Any] = {
                "id": event_id,
                "type": req.event_type,
                "whatsappSmbMessageEcho": {
                    "id": wamid,
                    "from": settings.wa_business_number or "+910000000000",
                    "to": req.phone.strip(),
                    "type": "text",
                    "text": {"body": req.text.strip()},
                },
            }
        else:
            raw_event = {
                "id": event_id,
                "type": req.event_type,
                "whatsappInboundMessage": {
                    "id": wamid,
                    "from": req.phone.strip(),
                    "customerProfile": {"name": req.name.strip()},
                    "type": "text",
                    "text": {"body": req.text.strip()},
                },
            }

        raw_payload = json.dumps(raw_event)
        raw_bytes = raw_payload.encode("utf-8")
        sig_secret = settings.ycloud_webhook_secret or "ephemeral_agent_selftest_secret"
        ts = str(int(time.time()))
        sig_hex = hmac.new(
            sig_secret.encode("utf-8"),
            f"{ts}.".encode("utf-8") + raw_bytes,
            hashlib.sha256,
        ).hexdigest()
        sig_header = f"t={ts},s={sig_hex}"
        sig_verified = valid_ycloud_signature(raw_bytes, sig_header, secret=sig_secret)
        if not sig_verified:
            raise HTTPException(status_code=500, detail="Webhook signature self-check failed.")

    await _enqueue_event(event_id, req.event_type, raw_payload)

    jobs_completed = 0
    lead_summary: dict[str, Any] | None = None
    for _ in range(6):
        async with pool.connection() as conn:
            jobs_completed += await _claim_and_run_pending_jobs(conn, limit=10)
            await conn.commit()
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT COUNT(*) AS cnt FROM jobs WHERE status IN ('pending', 'running')"
                )
                active_row = await cur.fetchone() or {}
                remaining = int(active_row.get("cnt") or 0)
        if remaining == 0:
            break
        await asyncio.sleep(0.2)

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT c.id AS contact_id, c.name, c.phone,
                       l.score, l.latest_intent, l.latest_sentiment, l.followup_plan,
                       l.message_count, l.urgency, l.insight_summary
                FROM contacts c
                LEFT JOIN leads l ON l.contact_id = c.id
                WHERE c.phone = %s
                LIMIT 1
                """,
                (req.phone.strip(),),
            )
            lead_summary = await cur.fetchone()

    return {
        "status": "verified",
        "provider": req.provider,
        "event_id": event_id,
        "event_type": req.event_type,
        "signature_verified": sig_verified,
        "worker_jobs_completed": jobs_completed,
        "used_ephemeral_secret": used_ephemeral,
        "lead": lead_summary,
    }


@router.post("/configure-single-user")
async def configure_single_user_pipeline(payload: ConfigureSingleUserRequest) -> dict[str, Any]:
    """Configure single-user privacy lock, manual-chat hard lock, and debounce delay."""
    updates = {
        "SINGLE_USER_LOCK_ENABLED": "true" if payload.single_user_lock_enabled else "false",
        "TARGET_LEAD_PHONE": payload.target_lead_phone.strip(),
        "TARGET_LEAD_NAME": payload.target_lead_name.strip(),
        "MANUAL_CHAT_ONLY": "true" if payload.manual_chat_only else "false",
        "ANALYSIS_DEBOUNCE_SECONDS": str(payload.analysis_debounce_seconds),
    }
    written = persist_env_updates(
        updates,
        allow_empty_keys=("TARGET_LEAD_PHONE", "TARGET_LEAD_NAME"),
    )
    return {
        "status": "updated",
        "single_user_lock_enabled": settings.single_user_lock_enabled,
        "target_lead_phone": settings.target_lead_phone,
        "target_lead_name": settings.target_lead_name,
        "manual_chat_only": settings.manual_chat_only,
        "analysis_debounce_seconds": settings.analysis_debounce_seconds,
        "updated_files": written,
    }


@router.post("/sync-sheets")
async def sync_leads_to_google_sheets() -> dict[str, Any]:
    """Sync SmartLead database leads directly to the configured Google Sheet tab."""
    if not settings.google_sheet_id.strip():
        raise HTTPException(
            status_code=400,
            detail="GOOGLE_SHEET_ID is not configured in .env yet.",
        )
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT l.id, c.phone, c.name, l.score, l.stage, l.product_interest,
                       l.quantity, l.target_date, c.opted_out, l.next_followup_at,
                       l.notes, l.updated_at
                FROM leads l
                JOIN contacts c ON c.id = l.contact_id
                ORDER BY l.updated_at DESC
                LIMIT 500
                """
            )
            rows = await cur.fetchall()
    synced_count = await sync_leads_to_sheet(rows)
    return {
        "status": "synced" if synced_count or not rows else "skipped",
        "rows_synced": synced_count,
        "total_leads": len(rows),
        "sheet_tab": settings.google_sheet_tab,
    }


@router.post("/fetch-whapi-history")
async def fetch_whapi_history_to_db(payload: FetchWhapiHistoryRequest | None = None) -> dict[str, Any]:
    """Fetch existing WhatsApp chats/messages from Whapi.Cloud REST API and store them in the DB."""
    req = payload or FetchWhapiHistoryRequest()
    if not settings.whapi_api_token.strip():
        raise HTTPException(
            status_code=400,
            detail="WHAPI_API_TOKEN is not configured yet. Connect Whapi.Cloud first or import a WhatsApp .txt export.",
        )

    client = WhapiClient()
    targets: list[tuple[str, str | None]] = []
    if req.chat_phone.strip():
        targets.append((normalize_whapi_recipient(req.chat_phone), None))
    else:
        try:
            chats = await client.list_chats(count=min(500, req.chat_limit * 3))
        except httpx.HTTPStatusError as exc:
            raise HTTPException(status_code=400, detail=f"Whapi rejected /chats fetch: {exc}") from exc
        except WhapiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        for ch in chats:
            cid = str(ch.get("id") or "").strip()
            if not cid or any(s in cid for s in ("@g.us", "@broadcast", "@newsletter")):
                continue
            if ch.get("type") and ch.get("type") not in ("contact", "private"):
                continue
            targets.append((cid, str(ch.get("name") or "").strip() or None))
            if len(targets) >= req.chat_limit:
                break

    chats_scanned = 0
    messages_fetched = 0
    messages_inserted = 0
    touched_cids: list[str] = []
    seen_cids: set[str] = set()

    async with pool.connection() as conn:
        for chat_id, chat_name in targets:
            try:
                raw_msgs = await client.list_chat_messages(chat_id, count=req.messages_per_chat)
            except httpx.HTTPStatusError as exc:
                raise HTTPException(status_code=400, detail=f"Whapi rejected /messages/list fetch: {exc}") from exc
            except WhapiError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc

            chats_scanned += 1
            phone = extract_phone_from_whapi(chat_id)
            if not phone:
                continue

            contact_id = await _upsert_contact(conn, phone, chat_name)
            for msg in raw_msgs:
                if not isinstance(msg, dict):
                    continue
                messages_fetched += 1
                wamid = str(msg.get("id") or "").strip()
                if not wamid:
                    continue
                is_outbound = bool(msg.get("from_me", False))
                direction = "outbound" if is_outbound else "inbound"
                body, msg_type = _extract_body(msg)
                sent_at = _parse_ts(msg.get("timestamp"))
                sender_name = str(msg.get("from_name") or chat_name or "").strip() or None
                if not is_outbound and sender_name:
                    contact_id = await _upsert_contact(conn, phone, sender_name)

                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                        VALUES (%s, %s, %s, 'history', %s, %s, %s)
                        ON CONFLICT (wamid) DO NOTHING
                        RETURNING id
                        """,
                        (wamid, contact_id, direction, body, msg_type, sent_at),
                    )
                    inserted_row = await cur.fetchone()
                    if inserted_row is not None:
                        messages_inserted += 1
                        await cur.execute(
                            """
                            INSERT INTO excel_message_sync (message_id, status)
                            VALUES (%s, 'pending')
                            ON CONFLICT (message_id) DO NOTHING
                            """,
                            (str(inserted_row["id"]),),
                        )
                        if contact_id not in seen_cids:
                            seen_cids.add(contact_id)
                            touched_cids.append(contact_id)

        if req.analyze:
            for cid in touched_cids:
                await _process_analyze_marketing(conn, {"contact_id": cid})
        await conn.commit()

    return {
        "status": "fetched",
        "chats_scanned": chats_scanned,
        "messages_fetched": messages_fetched,
        "messages_inserted": messages_inserted,
        "contacts_updated": len(touched_cids),
    }
