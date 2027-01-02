from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import require_owner
from app.config import settings
from app.db import pool
from app.schemas import PauseRequest
from app.services.export_parser import parse_export_text
from app.services.gemini import gemini_service
from app.services.scoring import compute_lead_score, followup_plan_for
from app.services.takeover import pause_until
from app.services.workspaces import current_workspace_email
from app.workers.message_worker import _demo_text_analysis

router = APIRouter(prefix="/chats", tags=["chats"], dependencies=[Depends(require_owner)])


class ChatExportImportRequest(BaseModel):
    contact_phone: str = Field(..., min_length=6, max_length=32)
    contact_name: str | None = None
    owner_name: str = "O-Mission Crafting"
    export_text: str = Field(..., min_length=2)
    analyze: bool = True


@router.get("")
async def list_chats(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    c.id,
                    c.phone,
                    c.name,
                    c.opted_out,
                    c.bot_paused_until,
                    c.last_inbound_at,
                    l.score AS lead_score,
                    l.stage AS lead_stage,
                    (
                        SELECT COUNT(*) FROM leads lx
                        WHERE lx.contact_id = c.id
                    ) AS order_count,
                    (
                        SELECT m.body FROM messages m
                        WHERE m.contact_id = c.id
                        ORDER BY m.sent_at DESC LIMIT 1
                    ) AS last_message,
                    (
                        SELECT m.sent_at FROM messages m
                        WHERE m.contact_id = c.id
                        ORDER BY m.sent_at DESC LIMIT 1
                    ) AS last_message_at,
                    (
                        SELECT COUNT(*) FROM drafts d
                        WHERE d.contact_id = c.id AND d.status = 'pending'
                    ) AS pending_drafts
                FROM contacts c
                LEFT JOIN leads l ON l.id = (
                    SELECT l2.id FROM leads l2
                    WHERE l2.contact_id = c.id
                    ORDER BY COALESCE(l2.order_number, 1) DESC, COALESCE(l2.last_interaction_at, l2.updated_at) DESC
                    LIMIT 1
                )
                WHERE c.workspace_email = %s
                ORDER BY COALESCE(
                    (SELECT MAX(sent_at) FROM messages m WHERE m.contact_id = c.id),
                    c.updated_at
                ) DESC
                LIMIT %s OFFSET %s
                """,
                (current_workspace_email(), limit, offset),
            )
            rows = await cur.fetchall()
    return {"items": rows, "count": len(rows)}


@router.get("/messages/inbox")
async def list_inbox_messages(
    search: str | None = Query(default=None),
    score: str | None = Query(default=None),
    excel_status: str | None = Query(default=None),
    direction: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    """Message-level inbox for WhatsApp Inbox UI & Excel Online sync monitoring."""
    conditions: list[str] = ["c.workspace_email = %s"]
    params: list[object] = [current_workspace_email()]

    if search and search.strip():
        q = f"%{search.strip().lower()}%"
        conditions.append("(LOWER(c.phone) LIKE %s OR LOWER(COALESCE(c.name, '')) LIKE %s OR LOWER(m.body) LIKE %s)")
        params.extend([q, q, q])
    if score in ("Hot", "Warm", "Cold"):
        conditions.append("COALESCE(l.score, 'Cold') = %s")
        params.append(score)
    if excel_status in ("pending", "synced", "failed", "skipped"):
        conditions.append("COALESCE(ems.status, m.excel_sync_status, 'pending') = %s")
        params.append(excel_status)
    if direction in ("inbound", "outbound"):
        conditions.append("m.direction = %s")
        params.append(direction)
    if date_from and date_from.strip():
        conditions.append("substr(CAST(m.sent_at AS TEXT), 1, 10) >= %s")
        params.append(date_from.strip()[:10])
    if date_to and date_to.strip():
        conditions.append("substr(CAST(m.sent_at AS TEXT), 1, 10) <= %s")
        params.append(date_to.strip()[:10])

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT
                    m.id,
                    COALESCE(m.wamid, CAST(m.id AS TEXT)) AS message_id,
                    m.wamid,
                    m.contact_id,
                    COALESCE(c.name, c.phone) AS customer_name,
                    c.phone AS phone_number,
                    m.body,
                    m.raw_type AS message_type,
                    m.direction,
                    m.source,
                    m.delivery_status,
                    m.sent_at AS received_at,
                    COALESCE(l.score, 'Cold') AS lead_score,
                    l.latest_intent,
                    CASE WHEN l.last_synced_at IS NOT NULL THEN 'synced' ELSE 'pending' END AS google_sheet_sync_status,
                    l.last_synced_at AS google_sheet_synced_at,
                    COALESCE(ems.status, m.excel_sync_status, 'pending') AS excel_sync_status,
                    COALESCE(ems.attempts, m.excel_sync_attempts, 0) AS excel_sync_attempts,
                    COALESCE(ems.last_error, m.excel_last_error) AS excel_last_error,
                    COALESCE(ems.synced_at, m.excel_synced_at) AS excel_synced_at,
                    COALESCE(ems.row_index, m.excel_row_index) AS excel_row_index
                FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                LEFT JOIN leads l ON l.id = (
                    SELECT l2.id FROM leads l2
                    WHERE l2.contact_id = c.id
                    ORDER BY COALESCE(l2.order_number, 1) DESC, COALESCE(l2.last_interaction_at, l2.updated_at) DESC
                    LIMIT 1
                )
                LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
                {where}
                ORDER BY m.sent_at DESC
                LIMIT %s OFFSET %s
                """,
                (*params, limit, offset),
            )
            items = await cur.fetchall()

            await cur.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN m.direction = 'inbound' THEN 1 ELSE 0 END) AS inbound,
                    SUM(CASE WHEN l.last_synced_at IS NOT NULL THEN 1 ELSE 0 END) AS sheet_synced,
                    SUM(CASE WHEN COALESCE(ems.status, m.excel_sync_status, 'pending') = 'synced' THEN 1 ELSE 0 END) AS synced,
                    SUM(CASE WHEN COALESCE(ems.status, m.excel_sync_status, 'pending') = 'pending' THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN COALESCE(ems.status, m.excel_sync_status, 'pending') = 'failed' THEN 1 ELSE 0 END) AS failed
                FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                LEFT JOIN leads l ON l.id = (
                    SELECT l2.id FROM leads l2
                    WHERE l2.contact_id = c.id
                    ORDER BY COALESCE(l2.order_number, 1) DESC, COALESCE(l2.last_interaction_at, l2.updated_at) DESC
                    LIMIT 1
                )
                LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
                WHERE c.workspace_email = %s
                """,
                (current_workspace_email(),),
            )
            stats = await cur.fetchone() or {}

    return {
        "items": items,
        "count": len(items),
        "summary": {
            "total": int(stats.get("total") or 0),
            "inbound": int(stats.get("inbound") or 0),
            "sheet_synced": int(stats.get("sheet_synced") or 0),
            "synced": int(stats.get("synced") or 0),
            "pending": int(stats.get("pending") or 0),
            "failed": int(stats.get("failed") or 0),
        },
    }


@router.get("/messages-feed")
async def messages_feed(limit: int = Query(default=50, ge=1, le=200)) -> dict:
    """Latest WhatsApp messages feed for the signed-in owner inbox (PR #3 route compatibility)."""
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT m.id, m.wamid, m.direction, m.source, m.body, m.raw_type,
                       m.delivery_status, m.sent_at, c.name, c.phone,
                       COALESCE(l.score, 'Cold') AS lead_score,
                       COALESCE(s.status, m.excel_sync_status, 'pending') AS excel_sync_status
                FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                LEFT JOIN leads l ON l.id = (
                    SELECT l2.id FROM leads l2
                    WHERE l2.contact_id = c.id
                    ORDER BY COALESCE(l2.order_number, 1) DESC, COALESCE(l2.last_interaction_at, l2.updated_at) DESC
                    LIMIT 1
                )
                LEFT JOIN excel_message_sync s ON s.message_id = m.id
                WHERE c.workspace_email = %s
                ORDER BY m.sent_at DESC
                LIMIT %s
                """,
                (current_workspace_email(), limit),
            )
            rows = await cur.fetchall()
    return {"items": rows, "count": len(rows)}


@router.get("/{chat_id}/messages")
async def get_chat_messages(
    chat_id: UUID,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id, phone, name, opted_out, bot_paused_until FROM contacts WHERE id = %s", (str(chat_id),))
            contact = await cur.fetchone()
            if not contact:
                raise HTTPException(status_code=404, detail="Chat not found")
            await cur.execute(
                """
                SELECT
                    l.id, COALESCE(l.order_number, 1) AS order_number, l.order_key, l.order_label,
                    l.source, l.score, l.stage, l.product_interest, l.service_needed, l.quantity,
                    l.rate, l.quality, l.target_date, l.order_size, l.delivery_through,
                    l.latest_intent, l.latest_sentiment, l.keywords, l.message_count,
                    l.inbound_count, l.outbound_count, l.last_interaction_at,
                    l.followup_status, l.followup_plan, l.next_followup_at, l.notes,
                    l.urgency, l.insight_summary,
                    cm.summary AS memory_summary, cm.budget, cm.requirement, cm.objections
                FROM leads l
                LEFT JOIN customer_memory cm ON cm.contact_id = l.contact_id
                WHERE l.contact_id = %s
                ORDER BY COALESCE(l.order_number, 1) ASC
                """,
                (str(chat_id),),
            )
            orders = await cur.fetchall()
            lead = orders[-1] if orders else None
            await cur.execute(
                """
                SELECT
                    m.id, m.wamid, m.direction, m.source, m.body, m.raw_type, m.delivery_status, m.sent_at,
                    m.excel_sync_status, m.excel_synced_at, m.excel_last_error,
                    ta.intent, ta.sentiment, ta.keywords, ta.summary AS analysis_summary, ta.lead_score
                FROM messages m
                LEFT JOIN text_analyses ta ON ta.message_id = m.id
                WHERE m.contact_id = %s
                ORDER BY m.sent_at DESC
                LIMIT %s
                """,
                (str(chat_id), limit),
            )
            messages = list(reversed(await cur.fetchall()))
    return {"contact": contact, "lead": lead, "orders": orders, "messages": messages}


@router.post("/{chat_id}/pause")
async def pause_chat(chat_id: UUID, payload: PauseRequest | None = None) -> dict:
    until = pause_until(payload.hours if payload else None)
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE contacts
                SET bot_paused_until = %s
                WHERE id = %s
                RETURNING id, bot_paused_until
                """,
                (until, str(chat_id)),
            )
            row = await cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Chat not found")
        await conn.commit()
    return {"status": "paused", "chat": row}


@router.post("/{chat_id}/resume")
async def resume_chat(chat_id: UUID) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE contacts
                SET bot_paused_until = NULL
                WHERE id = %s
                RETURNING id, bot_paused_until
                """,
                (str(chat_id),),
            )
            row = await cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Chat not found")
        await conn.commit()
    return {"status": "resumed", "chat": row}


@router.post("/import-export")
async def import_whatsapp_export(payload: ChatExportImportRequest) -> dict:
    """Import exported WhatsApp Business .txt chat with PII redaction and background AI scoring."""
    parsed = parse_export_text(payload.export_text, owner_name=payload.owner_name)
    valid_msgs = [
        m
        for m in parsed
        if m["body"] not in ("<Media omitted>", "image omitted", "video omitted")
    ]
    if not valid_msgs:
        raise HTTPException(
            status_code=400,
            detail="No WhatsApp chat messages found. Export chat without media from WhatsApp Business.",
        )

    phone = payload.contact_phone.strip()
    inserted = 0
    last_inbound_id = None
    last_inbound_body = ""
    inbound_added = 0
    outbound_added = 0
    latest_ts = valid_msgs[-1]["sent_at"]

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO contacts (workspace_email, phone, name, last_inbound_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (workspace_email, phone) DO UPDATE SET
                    name = COALESCE(NULLIF(EXCLUDED.name, ''), contacts.name),
                    updated_at = NOW()
                RETURNING id
                """,
                (current_workspace_email(), phone, (payload.contact_name or "").strip() or None, latest_ts),
            )
            contact_id = str((await cur.fetchone())["id"])

            for m in valid_msgs:
                await cur.execute(
                    """
                    INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                    VALUES (%s, %s, %s, 'export', %s, 'text', %s)
                    ON CONFLICT (wamid) DO NOTHING
                    RETURNING id
                    """,
                    (m["wamid"], contact_id, m["direction"], m["body"], m["sent_at"]),
                )
                row = await cur.fetchone()
                if row is not None:
                    inserted += 1
                    await cur.execute(
                        """
                        INSERT INTO excel_message_sync (message_id, status)
                        VALUES (%s, 'pending')
                        ON CONFLICT (message_id) DO NOTHING
                        """,
                        (str(row["id"]),),
                    )
                    if m["direction"] == "inbound":
                        inbound_added += 1
                        last_inbound_id = str(row["id"])
                        last_inbound_body = m["body"]
                    else:
                        outbound_added += 1
                elif m["direction"] == "inbound":
                    last_inbound_body = m["body"]

            from app.services.order_router import upsert_contact_order_lead

            await upsert_contact_order_lead(
                conn,
                contact_id=contact_id,
                source="export",
                inc_message_count=inserted,
                inc_inbound_count=inbound_added,
                inc_outbound_count=outbound_added,
                last_interaction_at=latest_ts,
                preserve_paused_existing=True,
            )

            score = None
            intent = None
            sentiment = None
            if payload.analyze and last_inbound_body:
                if settings.gemini_api_key:
                    analysis = await gemini_service.analyze_message(
                        incoming_text=last_inbound_body,
                        facts=[],
                        recent_messages=valid_msgs[-10:],
                    )
                else:
                    analysis = _demo_text_analysis(last_inbound_body)

                score, next_fu = compute_lead_score(analysis, text=last_inbound_body)
                plan = followup_plan_for(score)
                intent = analysis.intent
                sentiment = analysis.sentiment

                if last_inbound_id:
                    await cur.execute(
                        """
                        INSERT INTO text_analyses (
                            message_id, contact_id, intent, sentiment, keywords,
                            product_interest, requirements, summary, confidence, lead_score
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (message_id) DO NOTHING
                        """,
                        (
                            last_inbound_id,
                            contact_id,
                            analysis.intent,
                            analysis.sentiment,
                            analysis.keywords,
                            analysis.lead_details.product_interest,
                            analysis.lead_details.summary,
                            analysis.lead_details.summary,
                            analysis.confidence,
                            score,
                        ),
                    )
                await upsert_contact_order_lead(
                    conn,
                    contact_id=contact_id,
                    source="export",
                    score=score,
                    followup_plan=plan,
                    product_interest=analysis.lead_details.product_interest,
                    service_needed=analysis.lead_details.service_needed or analysis.lead_details.product_interest,
                    quantity=analysis.lead_details.quantity,
                    target_date=analysis.lead_details.target_date,
                    latest_intent=intent,
                    latest_sentiment=sentiment,
                    keywords=analysis.keywords,
                    next_followup_at=next_fu,
                    message_text=last_inbound_body,
                    preserve_paused_existing=True,
                )
        await conn.commit()

    return {
        "status": "imported",
        "contact_id": contact_id,
        "messages_parsed": len(valid_msgs),
        "messages_imported": inserted,
        "score": score,
        "intent": intent,
        "sentiment": sentiment,
    }
