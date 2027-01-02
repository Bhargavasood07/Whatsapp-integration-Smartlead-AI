from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_owner
from app.config import settings
from app.db import pool
from app.schemas import LeadPatchRequest
from app.services.excel_workbook import upsert_lead_entry_to_excel
from app.services.sheets import sync_google_sheet_bidirectional
from app.services.workspaces import current_workspace_email, workspace_setting

router = APIRouter(prefix="/leads", tags=["leads"], dependencies=[Depends(require_owner)])


@router.get("")
async def list_leads(
    score: str | None = Query(default=None),
    stage: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    conditions: list[str] = ["c.workspace_email = %s"]
    params: list[object] = [current_workspace_email()]
    if score:
        conditions.append("l.score = %s")
        params.append(score)
    if stage:
        conditions.append("l.stage = %s")
        params.append(stage)
    where = f"WHERE {' AND '.join(conditions)}"
    params.append(limit)

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT
                    l.id,
                    l.contact_id,
                    COALESCE(l.order_number, 1) AS order_number,
                    l.order_key,
                    l.order_label,
                    c.phone,
                    c.name,
                    c.opted_out,
                    c.bot_paused_until,
                    l.source,
                    l.score,
                    l.stage,
                    l.client_name,
                    l.sender_name,
                    l.product_interest,
                    l.service_needed,
                    l.quantity,
                    l.order_size,
                    l.rate,
                    l.quality,
                    l.target_date,
                    l.delivery_through,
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
                        SELECT COUNT(*) FROM leads lx
                        WHERE lx.contact_id = l.contact_id
                    ) AS contact_order_count,
                    (
                        SELECT m.body FROM messages m
                        WHERE m.contact_id = l.contact_id
                        ORDER BY m.sent_at DESC LIMIT 1
                    ) AS last_message_body,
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
                    COALESCE(l.last_interaction_at, l.updated_at) DESC,
                    COALESCE(l.order_number, 1) DESC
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
                RETURNING id, contact_id, COALESCE(order_number, 1) AS order_number, order_key, order_label,
                          source, score, stage, client_name, sender_name,
                          product_interest, service_needed, quantity, order_size, rate, quality,
                          target_date, delivery_through, latest_intent, latest_sentiment, keywords,
                          message_count, last_interaction_at, followup_status, followup_plan, notes,
                          urgency, insight_summary, next_followup_at, updated_at
                """,
                tuple(values),
            )
            row = await cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Lead not found")
            if "service_needed" in updates or "product_interest" in updates or "quantity" in updates:
                from app.services.order_router import build_order_key, build_order_label

                svc = row.get("service_needed") or row.get("product_interest")
                new_key = build_order_key(int(row.get("order_number") or 1), svc)
                new_lbl = build_order_label(int(row.get("order_number") or 1), svc, row.get("quantity"))
                await cur.execute(
                    "UPDATE leads SET order_key = %s, order_label = %s WHERE id = %s",
                    (new_key, new_lbl, str(lead_id)),
                )
                row["order_key"] = new_key
                row["order_label"] = new_lbl
            await cur.execute("SELECT phone, name FROM contacts WHERE id = %s", (str(row["contact_id"]),))
            contact = await cur.fetchone() or {}
        await conn.commit()

        if str(workspace_setting("google_sheet_id", "") or "").strip() and bool(workspace_setting("google_sheet_auto_sync_enabled", True)):
            try:
                await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=False)
            except Exception:
                pass

    if settings.excel_sync_enabled:
        try:
            upsert_lead_entry_to_excel(
                lead_row={
                    **row,
                    "phone": contact.get("phone"),
                    "name": contact.get("name"),
                    "order_quantity": row.get("quantity"),
                    "time_due": row.get("target_date"),
                }
            )
        except Exception:
            pass
    return {"status": "updated", "lead": row}
