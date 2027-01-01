from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_owner
from app.db import pool
from app.schemas import PauseRequest
from app.services.takeover import pause_until

router = APIRouter(prefix="/chats", tags=["chats"], dependencies=[Depends(require_owner)])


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
                LEFT JOIN leads l ON l.contact_id = c.id
                ORDER BY COALESCE(
                    (SELECT MAX(sent_at) FROM messages m WHERE m.contact_id = c.id),
                    c.updated_at
                ) DESC
                LIMIT %s OFFSET %s
                """,
                (limit, offset),
            )
            rows = await cur.fetchall()
    return {"items": rows, "count": len(rows)}


@router.get("/messages-feed")
async def messages_feed(limit: int = Query(default=50, ge=1, le=200)) -> dict:
    """Latest WhatsApp messages for the signed-in owner inbox."""
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT m.id, m.wamid, m.direction, m.source, m.body, m.raw_type,
                       m.delivery_status, m.sent_at, c.name, c.phone,
                       COALESCE(l.score, 'New') AS lead_score,
                       COALESCE(s.status, 'pending') AS excel_sync_status
                FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                LEFT JOIN leads l ON l.contact_id = c.id
                LEFT JOIN excel_message_sync s ON s.message_id = m.id
                ORDER BY m.sent_at DESC
                LIMIT %s
                """, (limit,))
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
                    l.id, l.source, l.score, l.stage, l.product_interest, l.quantity, l.target_date,
                    l.latest_intent, l.latest_sentiment, l.keywords, l.message_count,
                    l.inbound_count, l.outbound_count, l.last_interaction_at,
                    l.followup_status, l.followup_plan, l.next_followup_at, l.notes,
                    l.urgency, l.insight_summary,
                    cm.summary AS memory_summary, cm.budget, cm.requirement, cm.objections
                FROM leads l
                LEFT JOIN customer_memory cm ON cm.contact_id = l.contact_id
                WHERE l.contact_id = %s
                """,
                (str(chat_id),),
            )
            lead = await cur.fetchone()
            await cur.execute(
                """
                SELECT
                    m.id, m.wamid, m.direction, m.source, m.body, m.raw_type, m.delivery_status, m.sent_at,
                    ta.intent, ta.sentiment, ta.keywords, ta.summary AS analysis_summary, ta.lead_score
                FROM messages m
                LEFT JOIN text_analyses ta ON ta.message_id = m.id
                WHERE m.contact_id = %s
                ORDER BY m.sent_at DESC
                LIMIT %s
                """,
                (str(chat_id), limit),
            )
            messages = list(reversed(await cur.fetchall()))  # newest N, oldest first
    return {"contact": contact, "lead": lead, "messages": messages}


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
