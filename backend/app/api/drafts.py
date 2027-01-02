import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_owner
from app.db import pool
from app.schemas import ApproveDraftRequest, RejectDraftRequest
from app.services.openwa import OpenWAError
from app.services.whapi import WhapiError, get_whatsapp_client
from app.services.ycloud import YCloudError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/drafts", tags=["drafts"], dependencies=[Depends(require_owner)])


@router.get("")
async def list_drafts(
    status: str = Query(default="pending"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    d.id,
                    d.message_id,
                    d.contact_id,
                    c.phone,
                    c.name AS contact_name,
                    c.opted_out,
                    m.body AS customer_message,
                    d.text,
                    d.edited_text,
                    d.intent,
                    d.confidence,
                    d.needs_human,
                    d.action,
                    d.status,
                    d.used_fact_ids,
                    d.provider_wamid,
                    d.approved_at,
                    d.sent_at,
                    d.created_at
                FROM drafts d
                JOIN contacts c ON c.id = d.contact_id
                LEFT JOIN messages m ON m.id = d.message_id
                WHERE d.status = %s
                ORDER BY d.created_at DESC
                LIMIT %s
                """,
                (status, limit),
            )
            rows = await cur.fetchall()
    return {"items": rows, "count": len(rows)}


@router.post("/{draft_id}/approve")
async def approve_draft(
    draft_id: UUID,
    payload: ApproveDraftRequest | None = None,
) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT d.id, d.contact_id, d.text, d.status, d.provider_wamid,
                       c.phone, c.opted_out
                FROM drafts d
                JOIN contacts c ON c.id = d.contact_id
                WHERE d.id = %s
                """,
                (str(draft_id),),
            )
            draft = await cur.fetchone()
            if not draft:
                raise HTTPException(status_code=404, detail="Draft not found")
            if draft["opted_out"]:
                raise HTTPException(status_code=409, detail="Contact has opted out")
            # Idempotency check: prevent duplicate send if already sent
            if draft["status"] == "sent" and draft["provider_wamid"]:
                return {
                    "status": "already_sent",
                    "draft_id": str(draft_id),
                    "provider_wamid": draft["provider_wamid"],
                }
            if draft["status"] not in ("pending", "failed"):
                raise HTTPException(
                    status_code=409,
                    detail=f"Draft cannot be approved from status '{draft['status']}'",
                )

            edited = payload.edited_text.strip() if payload and payload.edited_text else None
            final_text = (edited or draft["text"] or "").strip()
            if not final_text:
                raise HTTPException(
                    status_code=400,
                    detail="Reply text cannot be empty. Please write a message before sending.",
                )
            new_status = "edited" if edited and edited != draft["text"] else "approved"

            await cur.execute(
                """
                UPDATE drafts
                SET edited_text = %s, status = %s, approved_at = NOW(), error_message = NULL
                WHERE id = %s
                """,
                (edited, new_status, str(draft_id)),
            )
        await conn.commit()

    # Send via configured WhatsApp provider outside DB transaction lock
    client = get_whatsapp_client()
    try:
        result = await client.send_text(
            to_phone=draft["phone"],
            body=final_text,
            external_id=f"draft:{draft_id}",
        )
        wamid = result.get("wamid") or result.get("id")
    except (YCloudError, WhapiError, OpenWAError, Exception) as exc:
        logger.error("Failed to send approved draft %s: %s", draft_id, type(exc).__name__)
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE drafts SET status = 'failed', error_message = %s WHERE id = %s",
                    (str(exc)[:500], str(draft_id)),
                )
            await conn.commit()
        raise HTTPException(status_code=502, detail="Failed to send message via WhatsApp provider")

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE drafts
                SET status = 'sent', provider_wamid = %s, sent_at = NOW()
                WHERE id = %s
                """,
                (wamid, str(draft_id)),
            )
            await cur.execute(
                """
                INSERT INTO messages (wamid, contact_id, direction, source, body, delivery_status, sent_at)
                VALUES (%s, %s, 'outbound', 'live', %s, 'sent', NOW())
                ON CONFLICT (wamid) DO NOTHING
                """,
                (wamid, str(draft["contact_id"]), final_text),
            )
            await cur.execute(
                """
                INSERT INTO auto_reply_log (contact_id, draft_id, idempotency_key, provider_wamid)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (str(draft["contact_id"]), str(draft_id), f"draft:{draft_id}", wamid),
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
                (str(draft["contact_id"]),),
            )
        await conn.commit()

    return {
        "status": "sent",
        "draft_id": str(draft_id),
        "provider_wamid": wamid,
        "text": final_text,
    }


@router.post("/{draft_id}/reject")
async def reject_draft(
    draft_id: UUID,
    payload: RejectDraftRequest | None = None,
) -> dict:
    reason = payload.reason if payload else None
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE drafts
                SET status = 'rejected', error_message = %s
                WHERE id = %s AND status IN ('pending', 'failed')
                RETURNING id, status
                """,
                (reason, str(draft_id)),
            )
            row = await cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Pending draft not found")
        await conn.commit()
    return {"status": "rejected", "draft": row}
