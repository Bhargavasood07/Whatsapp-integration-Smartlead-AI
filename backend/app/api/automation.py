import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_owner
from app.config import settings
from app.db import pool
from app.services.runtime_mode import (
    default_mode_from_env,
    get_runtime_mode,
    set_runtime_mode,
)
from app.services.takeover import is_within_customer_window
from app.services.ycloud import YCloudClient, YCloudError
from app.workers.message_worker import (
    _handle_inbound,
    _process_analyze_marketing,
    _process_generate_reply,
    _process_send_message,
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

    return {
        "mode": mode,
        "observe_only_mode": observe_only,
        "auto_send_enabled": auto_send,
        "auto_send_threshold": settings.auto_send_threshold,
        "local_demo_mode": settings.local_demo_mode,
        "outbound_messages": outbound_messages,
        "recent_drafts": recent_drafts,
    }


@router.post("/mode")
async def set_automation_mode(payload: AutomationModeRequest) -> dict:
    if settings.manual_chat_only and payload.mode != "observe":
        raise HTTPException(status_code=409, detail="MANUAL_CHAT_ONLY is enabled; only observe mode is available.")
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
    if settings.manual_chat_only:
        raise HTTPException(status_code=409, detail="MANUAL_CHAT_ONLY is enabled; direct WhatsApp sending is disabled.")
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
    client = YCloudClient()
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
    except YCloudError as exc:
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
                "SELECT id, payload FROM jobs WHERE type = 'analyze_marketing' "
                "AND status = 'pending' ORDER BY id DESC LIMIT 1"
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
