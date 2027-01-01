from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_owner
from app.db import pool
from app.schemas import LeadPatchRequest

router = APIRouter(prefix="/leads", tags=["leads"], dependencies=[Depends(require_owner)])


@router.get("")
async def list_leads(
    score: str | None = Query(default=None),
    stage: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    conditions: list[str] = []
    params: list[object] = []
    if score:
        conditions.append("l.score = %s")
        params.append(score)
    if stage:
        conditions.append("l.stage = %s")
        params.append(stage)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(limit)

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT
                    l.id,
                    l.contact_id,
                    c.phone,
                    c.name,
                    c.opted_out,
                    l.source,
                    l.score,
                    l.stage,
                    l.product_interest,
                    l.quantity,
                    l.target_date,
                    l.latest_intent,
                    l.latest_sentiment,
                    l.keywords,
                    l.message_count,
                    l.inbound_count,
                    l.outbound_count,
                    l.last_interaction_at,
                    l.followup_status,
                    l.followup_plan,
                    l.notes,
                    l.next_followup_at,
                    l.last_synced_at,
                    l.updated_at,
                    l.urgency,
                    l.insight_summary,
                    (
                        SELECT m.body FROM messages m
                        WHERE m.contact_id = l.contact_id AND m.source = 'echo'
                        ORDER BY m.sent_at DESC LIMIT 1
                    ) AS last_manual_reply
                FROM leads l
                JOIN contacts c ON c.id = l.contact_id
                {where}
                ORDER BY
                    CASE l.score WHEN 'Hot' THEN 1 WHEN 'Warm' THEN 2 ELSE 3 END,
                    COALESCE(l.last_interaction_at, l.updated_at) DESC
                LIMIT %s
                """,
                tuple(params),
            )
            rows = await cur.fetchall()
    return {"items": rows, "count": len(rows)}


@router.patch("/{lead_id}")
async def update_lead(lead_id: UUID, payload: LeadPatchRequest) -> dict:
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields supplied to update")

    set_clauses = [f"{col} = %s" for col in updates.keys()]
    values = list(updates.values()) + [str(lead_id)]

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                UPDATE leads
                SET {', '.join(set_clauses)}
                WHERE id = %s
                RETURNING id, contact_id, source, score, stage, product_interest, quantity, target_date,
                          latest_intent, latest_sentiment, keywords, message_count, last_interaction_at,
                          followup_status, followup_plan, notes, next_followup_at, updated_at
                """,
                tuple(values),
            )
            row = await cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Lead not found")
        await conn.commit()
    return {"status": "updated", "lead": row}
