"""Background PostgreSQL job queue worker for WA-SmartLead AI.

In OBSERVE_ONLY_MODE=true (MVP default):
  - Captures both inbound customer messages and outgoing owner echoes.
  - Runs background AI text analysis (intent, sentiment, keywords, requirements)
    and classifies leads into Hot / Warm / Cold with follow-up plans.
  - NEVER sends or queues automated WhatsApp replies; manual chat stays 100% manual.
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import settings
from app.db import pool
from app.logging_utils import configure_logging
from app.schemas import GeminiAnalysis, LeadDetails
from app.services.gemini import gemini_service
from app.services.memory import (
    get_customer_memory,
    get_recent_messages,
    get_style_examples,
    retrieve_approved_facts,
    upsert_customer_memory,
)
from app.services.rules import decide
from app.services.runtime_mode import get_runtime_mode
from app.services.scoring import compute_lead_score, followup_plan_for
from app.services.sheets import notify_n8n
from app.services.takeover import (
    is_chat_paused,
    is_opt_out_message,
    is_within_customer_window,
    pause_until,
)
from app.services.ycloud import YCloudClient
from app.workers.history_import import (
    _extract_body,
    _parse_ts,
    _upsert_contact,
    handle_app_state_sync,
    handle_history_event,
)

logger = logging.getLogger(__name__)


async def _enqueue_job(conn: Any, job_type: str, payload: dict[str, Any], delay_seconds: int = 0) -> None:
    run_at = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    async with conn.cursor() as cur:
        await cur.execute(
            "INSERT INTO jobs (type, payload, run_at) VALUES (%s, %s::jsonb, %s)",
            (job_type, json.dumps(payload), run_at),
        )


async def _claim_next_job(conn: Any) -> dict[str, Any] | None:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            WITH next_job AS (
                SELECT id
                FROM jobs
                WHERE status = 'pending'
                  AND run_at <= NOW()
                  AND attempts < max_attempts
                ORDER BY run_at ASC, id ASC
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
        return await cur.fetchone()


def _demo_text_analysis(body: str) -> GeminiAnalysis:
    """Deterministic text analysis used only when LOCAL_DEMO_MODE=true and GEMINI_API_KEY is unset."""
    lower = body.lower()
    qty_match = re.search(r"\b(\d+)\s*(?:boxes|hampers|units|pcs|pieces)?\b", lower)
    qty = qty_match.group(1) if qty_match else None
    date_match = re.search(
        r"\b(\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*)\b",
        lower,
    )
    target_date = date_match.group(1) if date_match else None

    kw_candidates = [
        k
        for k in (
            "gift box",
            "hampers",
            "custom",
            "wedding",
            "corporate",
            "bulk",
            "price",
            "quote",
            "upi",
            "order",
            "delivery",
            "refund",
            "damaged",
        )
        if k in lower
    ]
    if not kw_candidates:
        kw_candidates = [w for w in re.findall(r"[a-z]{4,}", lower)[:4]]

    if any(w in lower for w in ("refund", "damaged", "complaint", "broken", "cracked")):
        return GeminiAnalysis(
            intent="complaint",
            sentiment="negative",
            keywords=kw_candidates[:5],
            draft_reply="",
            confidence=0.95,
            needs_human=True,
            lead_details=LeadDetails(
                product_interest="Order issue / replacement",
                summary="Customer raised a product quality or refund concern.",
            ),
        )
    if any(w in lower for w in ("human", "person", "agent", "call")):
        return GeminiAnalysis(
            intent="human_request",
            sentiment="urgent",
            keywords=kw_candidates[:5],
            draft_reply="",
            confidence=0.96,
            needs_human=True,
            lead_details=LeadDetails(summary="Customer asked to speak directly with the owner."),
        )
    if any(w in lower for w in ("order", "pay", "upi", "book", "confirm")):
        return GeminiAnalysis(
            intent="custom_order" if "custom" in lower else "payment",
            sentiment="urgent" if target_date else "positive",
            keywords=kw_candidates[:5],
            draft_reply=(
                "Thank you for choosing O-Mission Crafting! We have noted your order details "
                "and our owner will confirm production timeline and payment details shortly."
            ),
            confidence=0.93,
            needs_human=True,
            lead_details=LeadDetails(
                asks_price=any(w in lower for w in ("price", "quote", "cost")),
                asks_customisation="custom" in lower,
                asks_to_order_or_pay=True,
                quantity=qty,
                target_date=target_date,
                product_interest="Custom crafted hampers/boxes",
                summary="High-intent buyer ready to order or pay.",
            ),
        )
    if any(w in lower for w in ("price", "cost", "quote", "discount", "bulk", "custom")):
        return GeminiAnalysis(
            intent="pricing",
            sentiment="positive",
            keywords=kw_candidates[:5],
            draft_reply=(
                "Thanks for contacting O-Mission Crafting! Our team is preparing your exact "
                "quote and customisation options and will share it shortly."
            ),
            confidence=0.88,
            needs_human=True,
            lead_details=LeadDetails(
                asks_price=True,
                asks_customisation="custom" in lower,
                quantity=qty,
                target_date=target_date,
                product_interest="Custom crafted order",
                summary="Customer requested pricing or customisation details.",
            ),
        )
    if any(w in lower for w in ("hours", "timing", "open", "delivery", "deliver", "ship", "catalog")):
        intent_val = "hours" if ("hour" in lower or "timing" in lower or "open" in lower) else (
            "shipping" if ("deliver" in lower or "ship" in lower) else "catalog"
        )
        return GeminiAnalysis(
            intent=intent_val,
            sentiment="positive",
            keywords=kw_candidates[:5],
            draft_reply=(
                "Welcome to O-Mission Crafting! You may receive automated replies for common questions "
                "(reply 'human' anytime to reach the owner, or 'STOP' to opt out). "
                "We craft custom gift hampers & boxes and ship pan-India — feel free to share what you are looking for!"
            ),
            confidence=0.91,
            needs_human=False,
            lead_details=LeadDetails(
                product_interest="Catalog & delivery inquiry",
                summary="Safe FAQ / hours / shipping inquiry eligible for automated WhatsApp reply.",
            ),
        )
    return GeminiAnalysis(
        intent="greeting",
        sentiment="neutral",
        keywords=kw_candidates[:5],
        draft_reply=(
            "Hello from O-Mission Crafting! Thanks for messaging us. "
            "Let us know the occasion, quantity, or product style you have in mind and we will be happy to assist."
        ),
        confidence=0.87,
        needs_human=False,
        lead_details=LeadDetails(
            product_interest="General catalog inquiry",
            summary="General greeting or browsing inquiry.",
        ),
    )


async def _handle_inbound(conn: Any, raw_event: dict[str, Any]) -> None:
    msg = raw_event.get("whatsappInboundMessage") or raw_event.get("data") or {}
    from_phone = str(msg.get("from") or "")
    if not from_phone:
        logger.warning("Inbound webhook missing 'from' field")
        return
    customer_profile = msg.get("customerProfile") or {}
    name = customer_profile.get("name")
    wamid = msg.get("wamid") or msg.get("id")
    body, msg_type = _extract_body(msg)
    sent_at = _parse_ts(msg.get("sendTime") or msg.get("timestamp"))

    contact_id = await _upsert_contact(conn, from_phone, name)
    opted_out_now = is_opt_out_message(body)

    async with conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE contacts
            SET last_inbound_at = GREATEST(COALESCE(last_inbound_at, %s), %s),
                opted_out = opted_out OR %s
            WHERE id = %s
            RETURNING opted_out, bot_paused_until
            """,
            (sent_at, sent_at, opted_out_now, contact_id),
        )
        contact = await cur.fetchone()

        await cur.execute(
            """
            INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
            VALUES (%s, %s, 'inbound', 'live', %s, %s, %s)
            ON CONFLICT (wamid) DO NOTHING
            RETURNING id
            """,
            (wamid, contact_id, body, msg_type, sent_at),
        )
        inserted = await cur.fetchone()
        if inserted is None:
            logger.info("Duplicate inbound wamid ignored.")
            return

        message_id = str(inserted["id"])

        await cur.execute(
            """
            INSERT INTO leads (contact_id, source, message_count, inbound_count, last_interaction_at)
            VALUES (%s, 'whatsapp', 1, 1, %s)
            ON CONFLICT (contact_id) DO UPDATE SET
                message_count = leads.message_count + 1,
                inbound_count = leads.inbound_count + 1,
                last_interaction_at = GREATEST(COALESCE(leads.last_interaction_at, %s), %s),
                updated_at = NOW()
            """,
            (contact_id, sent_at, sent_at, sent_at),
        )

    _, observe_only, _ = await get_runtime_mode(conn)

    if (opted_out_now or contact["opted_out"]) and not observe_only:
        logger.info("Skipping AI reply for opted-out contact.")
        return

    if not observe_only and is_chat_paused(contact["bot_paused_until"]):
        logger.info("Skipping AI reply because chat is paused (human takeover).")
        return

    await _enqueue_job(
        conn,
        "generate_reply",
        {"contact_id": contact_id, "message_id": message_id, "body": body},
    )


async def _handle_echo(conn: Any, raw_event: dict[str, Any]) -> None:
    """Owner replied from the WhatsApp Business phone app."""
    msg = raw_event.get("whatsappSmbMessageEcho") or raw_event.get("data") or {}
    to_phone = str(msg.get("to") or "")
    if not to_phone:
        return
    wamid = msg.get("wamid") or msg.get("id")
    body, msg_type = _extract_body(msg)
    sent_at = _parse_ts(msg.get("sendTime") or msg.get("timestamp"))
    contact_id = await _upsert_contact(conn, to_phone)

    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
            VALUES (%s, %s, 'outbound', 'echo', %s, %s, %s)
            ON CONFLICT (wamid) DO NOTHING
            RETURNING id
            """,
            (wamid, contact_id, body, msg_type, sent_at),
        )
        inserted = await cur.fetchone()
        if inserted is not None:
            await cur.execute(
                """
                INSERT INTO leads (contact_id, source, message_count, outbound_count, last_interaction_at)
                VALUES (%s, 'whatsapp', 1, 1, %s)
                ON CONFLICT (contact_id) DO UPDATE SET
                    message_count = leads.message_count + 1,
                    outbound_count = leads.outbound_count + 1,
                    last_interaction_at = GREATEST(COALESCE(leads.last_interaction_at, %s), %s),
                    updated_at = NOW()
                """,
                (contact_id, sent_at, sent_at, sent_at),
            )

        _, observe_only, _ = await get_runtime_mode(conn)
        if not observe_only:
            until = pause_until()
            await cur.execute(
                "UPDATE contacts SET bot_paused_until = %s WHERE id = %s",
                (until, contact_id),
            )
    logger.info("Recorded outgoing manual chat echo from WhatsApp app.")


async def _handle_message_updated(conn: Any, raw_event: dict[str, Any]) -> None:
    msg = raw_event.get("whatsappMessage") or raw_event.get("data") or {}
    wamid = msg.get("wamid") or msg.get("id")
    status = msg.get("status")
    if not wamid or not status:
        return
    async with conn.cursor() as cur:
        await cur.execute(
            "UPDATE messages SET delivery_status = %s WHERE wamid = %s",
            (str(status), str(wamid)),
        )


async def _process_route_event(conn: Any, payload: dict[str, Any]) -> None:
    event_id = payload.get("event_id")
    async with conn.cursor() as cur:
        await cur.execute("SELECT type, raw FROM events WHERE id = %s", (event_id,))
        event = await cur.fetchone()
    if not event:
        logger.warning("Event %s not found; skipping.", event_id)
        return

    event_type = event["type"]
    raw_event = event["raw"]
    if isinstance(raw_event, str):
        raw_event = json.loads(raw_event)

    if event_type == "whatsapp.inbound_message.received":
        await _handle_inbound(conn, raw_event)
    elif event_type == "whatsapp.smb.history":
        await handle_history_event(conn, raw_event, settings.wa_business_number)
    elif event_type == "whatsapp.smb.message.echoes":
        await _handle_echo(conn, raw_event)
    elif event_type == "whatsapp.smb.app.state.sync":
        await handle_app_state_sync(conn, raw_event)
    elif event_type == "whatsapp.message.updated":
        await _handle_message_updated(conn, raw_event)
    else:
        logger.info("Ignoring unsupported event type: %s", event_type)


async def _process_generate_reply(conn: Any, payload: dict[str, Any]) -> None:
    contact_id = payload["contact_id"]
    message_id = payload["message_id"]
    body = payload.get("body", "")

    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT id, phone, name, opted_out, bot_paused_until, last_inbound_at
            FROM contacts WHERE id = %s
            """,
            (contact_id,),
        )
        contact = await cur.fetchone()
        if not contact:
            return
        await cur.execute(
            """
            SELECT COUNT(*) AS cnt FROM auto_reply_log
            WHERE contact_id = %s AND sent_at >= NOW() - INTERVAL '1 hour'
            """,
            (contact_id,),
        )
        hourly_count = int((await cur.fetchone())["cnt"])

    recent_messages = await get_recent_messages(conn, contact_id, limit=10)
    style_examples = await get_style_examples(conn, limit=5)
    customer_mem = await get_customer_memory(conn, contact_id)

    facts: list[dict[str, Any]] = []
    if settings.gemini_api_key:
        try:
            query_vec = await gemini_service.embed_text(body, task_type="RETRIEVAL_QUERY")
            facts = await retrieve_approved_facts(conn, query_vec, match_count=5)
        except Exception as exc:
            logger.warning("Retrieval failed (%s); continuing without facts.", type(exc).__name__)

        analysis = await gemini_service.analyze_message(
            incoming_text=body,
            facts=facts,
            recent_messages=recent_messages,
            style_examples=style_examples,
            customer_memory=customer_mem,
        )
    elif settings.local_demo_mode:
        analysis = _demo_text_analysis(body)
    else:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    score, next_followup_at = compute_lead_score(analysis, text=body)
    plan = followup_plan_for(score)

    await upsert_customer_memory(conn, contact_id, analysis)

    async with conn.cursor() as cur:
        # Store per-message text analysis (intent, sentiment, keywords, requirements)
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
                message_id,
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

        # Update lead classification, engagement, keywords & follow-up plan
        await cur.execute(
            """
            INSERT INTO leads (
                contact_id, source, score, product_interest, quantity, target_date,
                latest_intent, latest_sentiment, keywords, next_followup_at, followup_plan
            )
            VALUES (%s, 'whatsapp', %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (contact_id) DO UPDATE SET
                score = CASE
                    WHEN EXCLUDED.score = 'Hot' THEN 'Hot'
                    WHEN leads.score = 'Hot' THEN 'Hot'
                    WHEN EXCLUDED.score = 'Warm' THEN 'Warm'
                    ELSE leads.score
                END,
                followup_plan = CASE
                    WHEN EXCLUDED.score = 'Hot' OR leads.score = 'Hot' THEN 'Priority Follow-up'
                    WHEN EXCLUDED.score = 'Warm' OR leads.score = 'Warm' THEN 'Regular Follow-up'
                    ELSE 'Long-Term Nurturing'
                END,
                product_interest = COALESCE(EXCLUDED.product_interest, leads.product_interest),
                quantity = COALESCE(EXCLUDED.quantity, leads.quantity),
                target_date = COALESCE(EXCLUDED.target_date, leads.target_date),
                latest_intent = EXCLUDED.latest_intent,
                latest_sentiment = EXCLUDED.latest_sentiment,
                keywords = (
                    SELECT ARRAY(SELECT DISTINCT k FROM unnest(leads.keywords || EXCLUDED.keywords) AS k LIMIT 12)
                ),
                next_followup_at = LEAST(COALESCE(leads.next_followup_at, EXCLUDED.next_followup_at), EXCLUDED.next_followup_at),
                updated_at = NOW()
            """,
            (
                contact_id,
                score,
                analysis.lead_details.product_interest,
                analysis.lead_details.quantity,
                analysis.lead_details.target_date,
                analysis.intent,
                analysis.sentiment,
                analysis.keywords,
                next_followup_at,
                plan,
            ),
        )

    _, observe_only, auto_send = await get_runtime_mode(conn)

    # MVP Rule: Manual chat remains manual. In observe_only_mode, stop after background analysis.
    if observe_only:
        if score == "Hot":
            await notify_n8n(
                "webhook/owner-alert",
                {
                    "reason": "hot_lead",
                    "score": score,
                    "intent": analysis.intent,
                    "sentiment": analysis.sentiment,
                    "contact_name": contact["name"],
                    "message_preview": body[:240],
                },
            )
        return

    # Optional Phase-2 reply routing (active when mode is 'draft' or 'hybrid')
    paused = is_chat_paused(contact["bot_paused_until"])
    in_window = is_within_customer_window(contact["last_inbound_at"])
    mode = "hybrid" if auto_send else "manual"
    action = decide(
        mode,
        analysis,
        in_window,
        paused,
        opted_out=bool(contact["opted_out"]),
        hourly_auto_count=hourly_count,
        has_grounded_facts=bool(facts) or settings.local_demo_mode,
        auto_send_enabled=auto_send,
    )

    draft_status = "skipped" if action == "skip" else "pending"
    valid_uuids = [str(f["id"]) for f in facts if str(f["id"]) in set(analysis.used_fact_ids)]

    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO drafts (
                message_id, contact_id, text, intent, confidence, needs_human, action, status, used_fact_ids
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[])
            ON CONFLICT (message_id) WHERE message_id IS NOT NULL DO NOTHING
            RETURNING id
            """,
            (
                message_id,
                contact_id,
                analysis.draft_reply,
                analysis.intent,
                analysis.confidence,
                analysis.needs_human,
                action,
                draft_status,
                valid_uuids,
            ),
        )
        draft_row = await cur.fetchone()

    if not draft_row:
        return
    draft_id = str(draft_row["id"])

    if action == "send":
        await _enqueue_job(conn, "send_message", {"draft_id": draft_id})
    elif action == "alert_owner" or score == "Hot":
        await notify_n8n(
            "webhook/owner-alert",
            {
                "reason": action if action == "alert_owner" else "hot_lead",
                "score": score,
                "intent": analysis.intent,
                "draft_id": draft_id,
                "contact_name": contact["name"],
                "message_preview": body[:240],
            },
        )


async def _process_send_message(conn: Any, payload: dict[str, Any]) -> None:
    _, observe_only, _ = await get_runtime_mode(conn)
    if observe_only:
        logger.info("OBSERVE_ONLY_MODE active; ignoring send_message job.")
        return

    draft_id = payload["draft_id"]
    idem_key = f"draft:{draft_id}"

    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT provider_wamid FROM auto_reply_log WHERE idempotency_key = %s",
            (idem_key,),
        )
        earlier = await cur.fetchone()
        if earlier:
            logger.info("Skipping duplicate send for draft %s (already sent).", draft_id)
            return

        await cur.execute(
            """
            SELECT d.id, d.contact_id, d.text, d.edited_text, d.status,
                   c.phone, c.opted_out, c.bot_paused_until
            FROM drafts d
            JOIN contacts c ON c.id = d.contact_id
            WHERE d.id = %s
            """,
            (draft_id,),
        )
        draft = await cur.fetchone()
        if not draft or draft["opted_out"] or is_chat_paused(draft["bot_paused_until"]):
            return

    final_text = draft["edited_text"] or draft["text"]
    client = YCloudClient()
    result = await client.send_text(
        to_phone=draft["phone"],
        body=final_text,
        external_id=idem_key,
    )
    wamid = result.get("wamid") or result.get("id")

    async with conn.cursor() as cur:
        await cur.execute(
            "UPDATE drafts SET status = 'sent', provider_wamid = %s, sent_at = NOW() WHERE id = %s",
            (wamid, draft_id),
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
            (str(draft["contact_id"]), draft_id, idem_key, wamid),
        )


async def _process_daily_digest(conn: Any, _payload: dict[str, Any]) -> None:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM messages WHERE direction = 'inbound' AND sent_at >= NOW() - INTERVAL '24 hours') AS inbound_24h,
                (SELECT COUNT(*) FROM leads WHERE score = 'Hot' AND stage NOT IN ('Converted', 'Lost')) AS hot_leads,
                (SELECT COUNT(*) FROM leads WHERE score = 'Warm' AND stage NOT IN ('Converted', 'Lost')) AS warm_leads,
                (SELECT COUNT(*) FROM jobs WHERE status = 'failed') AS failed_jobs
            """
        )
        stats = await cur.fetchone()
    await notify_n8n("webhook/daily-digest", dict(stats or {}))


async def dispatch_job(conn: Any, job: dict[str, Any]) -> None:
    job_type = job["type"]
    payload = job["payload"] or {}
    if isinstance(payload, str):
        payload = json.loads(payload)

    if job_type == "route_event":
        await _process_route_event(conn, payload)
    elif job_type == "generate_reply":
        await _process_generate_reply(conn, payload)
    elif job_type == "send_message":
        await _process_send_message(conn, payload)
    elif job_type == "daily_digest":
        await _process_daily_digest(conn, payload)
    else:
        raise ValueError(f"Unknown job type: {job_type}")


async def run_worker(poll_interval: float = 1.5) -> None:
    configure_logging(settings.log_level)
    await pool.open()
    if not pool.is_open:
        raise RuntimeError("DATABASE_URL must be set to run message_worker.")
    logger.info(
        "WA-SmartLead AI worker started (observe_only_mode=%s, poll=%.1fs)",
        settings.observe_only_mode,
        poll_interval,
    )
    try:
        while True:
            job = None
            async with pool.connection() as conn:
                job = await _claim_next_job(conn)
                await conn.commit()

            if not job:
                await asyncio.sleep(poll_interval)
                continue

            job_id = job["id"]
            try:
                async with pool.connection() as conn:
                    await dispatch_job(conn, job)
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "UPDATE jobs SET status = 'done', last_error = NULL WHERE id = %s",
                            (job_id,),
                        )
                    await conn.commit()
            except Exception as exc:
                logger.error("Job %s (%s) failed: %s", job_id, job["type"], type(exc).__name__)
                attempts = int(job["attempts"])
                max_attempts = int(job["max_attempts"])
                new_status = "failed" if attempts >= max_attempts else "pending"
                backoff = min(300, 5 * (2 ** (attempts - 1)))
                next_run = datetime.now(timezone.utc) + timedelta(seconds=backoff)
                async with pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            """
                            UPDATE jobs
                            SET status = %s, last_error = %s, run_at = %s
                            WHERE id = %s
                            """,
                            (new_status, str(exc)[:1000], next_run, job_id),
                        )
                    await conn.commit()
    finally:
        await pool.close()


if __name__ == "__main__":
    import selectors
    import sys

    if sys.platform == "win32":
        asyncio.run(
            run_worker(),
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        asyncio.run(run_worker())
