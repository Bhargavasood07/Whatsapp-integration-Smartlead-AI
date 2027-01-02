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
import time
from typing import Any

from app.config import settings
from app.db import pool
from app.logging_utils import configure_logging
from app.schemas import GeminiAnalysis, LeadDetails, MarketingAnalysis
from app.services.env_sync import refresh_settings_if_env_changed
from app.services.excel_online import ExcelPersonalAccountError, excel_online_service
from app.services.excel_workbook import upsert_lead_entry_to_excel
from app.services.freemodel import trigger_cloud_workflow
from app.services.gemini import gemini_service
from app.services.lead_extractor import extract_lead_order_fields
from app.services.memory import (
    get_customer_memory,
    get_recent_messages,
    get_style_examples,
    retrieve_approved_facts,
    upsert_customer_memory,
)
from app.services.rules import decide
from app.services.runtime_mode import get_runtime_mode
from app.services.scoring import (
    compute_lead_score,
    compute_marketing_score,
    followup_plan_for,
)
from app.services.sheets import notify_n8n, record_analysis_metrics, sync_google_sheet_bidirectional
from app.services.takeover import (
    _to_utc_datetime,
    is_chat_paused,
    is_opt_out_message,
    is_within_customer_window,
    pause_until,
)
from app.services.whapi import get_whatsapp_client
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


async def _enqueue_analysis(
    conn: Any,
    contact_id: str,
    delay_seconds: int | None = None,
) -> None:
    """Debounce: keep a single pending analysis per contact, pushed back on each new message."""
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT id, payload FROM jobs WHERE type = 'analyze_marketing' AND status = 'pending'"
        )
        pending_rows = await cur.fetchall()
        for row in pending_rows:
            pl = row.get("payload") or {}
            if isinstance(pl, str):
                try:
                    pl = json.loads(pl)
                except Exception:
                    pl = {}
            if str(pl.get("contact_id") or "") == str(contact_id):
                await cur.execute("DELETE FROM jobs WHERE id = %s", (row["id"],))
    delay = settings.analysis_debounce_seconds if delay_seconds is None else delay_seconds
    await _enqueue_job(
        conn,
        "analyze_marketing",
        {"contact_id": contact_id},
        delay_seconds=delay,
    )


async def _claim_next_job(conn: Any) -> dict[str, Any] | None:
    async with conn.cursor() as cur:
        if pool.dialect == "sqlite":
            await cur.execute(
                """
                UPDATE jobs
                SET status = 'running', attempts = attempts + 1, locked_at = NOW()
                WHERE id = (
                    SELECT id FROM jobs
                    WHERE status = 'pending' AND run_at <= NOW() AND attempts < max_attempts
                    ORDER BY run_at ASC, id ASC
                    LIMIT 1
                )
                RETURNING id, type, payload, attempts, max_attempts
                """
            )
            return await cur.fetchone()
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


async def _resolve_event_identity(
    conn: Any,
    raw_event: dict[str, Any],
    phone_val: str,
    name_val: str | None,
    *,
    is_outbound: bool,
) -> tuple[str, str | None]:
    from app.services.openwa_sync import (
        choose_best_customer_name,
        is_lid_jid,
        rehome_lid_contact_in_db,
        resolve_openwa_identity,
    )

    chat_hint = str(raw_event.get("openwa_chat_id") or "")
    phone = str(phone_val or "").strip()
    name = choose_best_customer_name(name_val, phone=phone)
    is_openwa = raw_event.get("source_provider") == "openwa" or bool(chat_hint) or is_lid_jid(phone)

    if is_openwa and (is_lid_jid(phone) or name is None):
        ident = await resolve_openwa_identity(
            chat_hint or phone,
            phone_hint=None if is_lid_jid(phone) else phone,
            name_hint=name,
            is_outbound=is_outbound,
        )
        r_phone = str(ident.get("phone") or "").strip()
        if r_phone:
            if (is_lid_jid(phone) or is_lid_jid(chat_hint)) and r_phone.startswith("+"):
                await rehome_lid_contact_in_db(conn, chat_hint or phone, r_phone, best_name=ident.get("name"))
            phone = r_phone
        name = choose_best_customer_name(ident.get("name"), name, phone=phone)
    elif is_openwa and is_lid_jid(chat_hint) and phone.startswith("+"):
        await rehome_lid_contact_in_db(conn, chat_hint, phone, best_name=name)
    return phone, name


async def _handle_inbound(conn: Any, raw_event: dict[str, Any]) -> None:
    msg = raw_event.get("whatsappInboundMessage") or raw_event.get("data") or {}
    from_phone = str(msg.get("from") or "")
    if not from_phone:
        logger.warning("Inbound webhook missing 'from' field")
        return
    customer_profile = msg.get("customerProfile") or {}
    from_phone, name = await _resolve_event_identity(
        conn, raw_event, from_phone, customer_profile.get("name"), is_outbound=False
    )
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
            INSERT INTO excel_message_sync (message_id, status)
            VALUES (%s, 'pending')
            ON CONFLICT (message_id) DO NOTHING
            """,
            (message_id,),
        )

    if settings.freemodel_execution_mode in ("cloud", "hybrid") and settings.freemodel_api_key:
        try:
            await trigger_cloud_workflow(
                from_phone=from_phone,
                name=name or "WhatsApp customer",
                text=body,
                msg_type=msg_type,
                message_id=wamid,
            )
        except Exception as exc:
            logger.warning("FreeModel cloud forward skipped (%s)", type(exc).__name__)

    _, observe_only, _ = await get_runtime_mode(conn)

    # Manual chat only / observe mode: run debounced marketing analysis in background.
    if settings.manual_chat_only or observe_only:
        await _enqueue_analysis(conn, contact_id)
        return

    async with conn.cursor() as cur:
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

    if opted_out_now or contact["opted_out"]:
        logger.info("Skipping AI reply for opted-out contact.")
        return

    if is_chat_paused(contact["bot_paused_until"]):
        logger.info("Skipping AI reply because chat is paused (human takeover).")
        return

    await _enqueue_job(
        conn,
        "generate_reply",
        {"contact_id": contact_id, "message_id": message_id, "body": body},
    )


async def _handle_echo(conn: Any, raw_event: dict[str, Any]) -> None:
    """Owner replied from the WhatsApp Business phone app."""
    msg = (
        raw_event.get("whatsappSmbMessageEcho")
        or raw_event.get("whatsappMessage")
        or raw_event.get("data")
        or {}
    )
    to_phone = str(msg.get("to") or "")
    if not to_phone:
        logger.warning("Echo webhook missing 'to' field")
        return
    customer_profile = msg.get("customerProfile") or {}
    to_phone, customer_name = await _resolve_event_identity(
        conn, raw_event, to_phone, customer_profile.get("name"), is_outbound=True
    )
    wamid = msg.get("wamid") or msg.get("id")
    body, msg_type = _extract_body(msg)
    sent_at = _parse_ts(msg.get("sendTime") or msg.get("createTime") or msg.get("timestamp"))
    contact_id = await _upsert_contact(conn, to_phone, customer_name)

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
        echo_row = await cur.fetchone()
        if echo_row is None:
            return
        await cur.execute(
            """
            INSERT INTO excel_message_sync (message_id, status)
            VALUES (%s, 'pending')
            ON CONFLICT (message_id) DO NOTHING
            """,
            (str(echo_row["id"]),),
        )

        _, observe_only, _ = await get_runtime_mode(conn)
        if not observe_only:
            await cur.execute(
                "UPDATE contacts SET bot_paused_until = %s WHERE id = %s",
                (pause_until(), contact_id),
            )
    await _enqueue_analysis(conn, contact_id)
    logger.info("Recorded manual reply echo from WhatsApp app; marketing analysis queued.")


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
        for cid in await handle_history_event(conn, raw_event, settings.wa_business_number):
            await _enqueue_analysis(conn, cid)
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
        if pool.dialect == "sqlite":
            await cur.execute("SELECT keywords FROM leads WHERE contact_id = %s", (contact_id,))
            existing_lead = await cur.fetchone()
            merged_kws = list(
                dict.fromkeys(((existing_lead or {}).get("keywords") or []) + (analysis.keywords or []))
            )[:12]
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
                    keywords = %s,
                    next_followup_at = COALESCE(MIN(leads.next_followup_at, EXCLUDED.next_followup_at), EXCLUDED.next_followup_at),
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
                    merged_kws,
                ),
            )
        else:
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
    if settings.excel_sync_enabled:
        await _enqueue_job(conn, "sync_excel", {"message_id": str(message_id)})


def _demo_marketing_analysis(text: str) -> MarketingAnalysis:
    """LOCAL_DEMO_MODE fallback when no Gemini key is set."""
    words = (
        "price",
        "pricing",
        "cost",
        "quote",
        "order",
        "box",
        "boxes",
        "hamper",
        "hampers",
        "custom",
        "deliver",
        "delivery",
        "pay",
        "upi",
        "bulk",
        "wedding",
        "gift",
        "discount",
        "rate",
        "catalog",
        "refund",
        "damaged",
        "complaint",
        "quality",
        "courier",
        "enquiry",
        "inquiry",
        "query",
    )
    lower = text.lower()
    if not any(w in lower for w in words):
        return MarketingAnalysis(is_marketing=False)
    demo = _demo_text_analysis(text)
    ld = demo.lead_details
    extracted = extract_lead_order_fields(text)
    urgency: Any = "low"
    if ld.asks_to_order_or_pay or any(u in lower for u in ("urgent", "asap", "friday", "tomorrow", "refund", "damaged")):
        urgency = "high"
    elif ld.asks_price or ld.asks_customisation or demo.intent in ("pricing", "quote", "custom_order"):
        urgency = "medium"
    elif extracted.get("urgency") in ("low", "medium", "high"):
        urgency = extracted["urgency"]
    return MarketingAnalysis(
        is_marketing=True,
        intent=demo.intent,
        sentiment=demo.sentiment,
        client_name=extracted.get("client_name"),
        sender_name=extracted.get("sender_name"),
        product_interest=ld.product_interest or extracted.get("service_needed"),
        service_needed=extracted.get("service_needed") or ld.product_interest,
        urgency=urgency,
        quantity=ld.quantity or extracted.get("order_quantity"),
        order_size=extracted.get("order_size"),
        rate=extracted.get("rate"),
        quality=extracted.get("quality"),
        target_date=ld.target_date or extracted.get("time_due"),
        delivery_through=extracted.get("delivery_through"),
        asks_price=ld.asks_price,
        asks_customisation=ld.asks_customisation,
        asks_to_order_or_pay=ld.asks_to_order_or_pay,
        keywords=demo.keywords,
        summary=ld.summary or "Business inquiry detected from conversation.",
    )


async def _process_analyze_marketing(conn: Any, payload: dict[str, Any]) -> None:
    t0 = time.perf_counter()
    contact_id = payload["contact_id"]
    thread = await get_recent_messages(conn, contact_id, limit=12)
    customer = [m["body"] for m in thread if m["direction"] == "inbound"]
    if not customer:
        return  # owner-only messages are not a lead

    if settings.gemini_api_key:
        analysis = await gemini_service.classify_thread(thread)
    elif settings.local_demo_mode:
        analysis = _demo_marketing_analysis("\n".join(m["body"] for m in thread[-4:]))
    else:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    if not analysis.is_marketing:
        logger.info("Thread is not marketing; lead left unchanged.")
        return

    score, next_followup_at = compute_marketing_score(analysis, "\n".join(customer[-3:]))
    plan = followup_plan_for(score)

    combined_customer_text = "\n".join(customer[-4:])
    async with conn.cursor() as cur:
        await cur.execute("SELECT phone, name FROM contacts WHERE id = %s", (contact_id,))
        contact_row = await cur.fetchone() or {}
        await cur.execute("SELECT score FROM leads WHERE contact_id = %s", (contact_id,))
        before = await cur.fetchone()

    sender_name = str(analysis.sender_name or contact_row.get("name") or "").strip() or None
    fallback_fields = extract_lead_order_fields(combined_customer_text, sender_name=sender_name)
    client_name = analysis.client_name or fallback_fields.get("client_name") or sender_name
    service_needed = analysis.service_needed or analysis.product_interest or fallback_fields.get("service_needed")
    quantity_val = analysis.quantity or fallback_fields.get("order_quantity")
    order_size_val = analysis.order_size or fallback_fields.get("order_size")
    rate_val = analysis.rate or fallback_fields.get("rate")
    quality_val = analysis.quality or fallback_fields.get("quality")
    target_date_val = analysis.target_date or fallback_fields.get("time_due")
    delivery_val = analysis.delivery_through or fallback_fields.get("delivery_through")

    async with conn.cursor() as cur:

        rank = {"Cold": 0, "Warm": 1, "Hot": 2}
        previous = before["score"] if before else None
        if previous and rank[previous] > rank[score]:
            score = previous
            plan = followup_plan_for(score)

        await cur.execute(
            """
            SELECT
                COUNT(*) AS total_cnt,
                SUM(CASE WHEN direction = 'inbound' THEN 1 ELSE 0 END) AS in_cnt,
                SUM(CASE WHEN direction = 'outbound' THEN 1 ELSE 0 END) AS out_cnt,
                MAX(sent_at) AS last_at
            FROM messages
            WHERE contact_id = %s
            """,
            (contact_id,),
        )
        counts = await cur.fetchone() or {}
        total_cnt = int(counts.get("total_cnt") or 0)
        in_cnt = int(counts.get("in_cnt") or 0)
        out_cnt = int(counts.get("out_cnt") or 0)
        last_at = counts.get("last_at") or datetime.now(timezone.utc)

        await cur.execute(
            """
            INSERT INTO leads (
                contact_id, source, score, followup_plan, product_interest, service_needed,
                client_name, sender_name, quantity, order_size, rate, quality,
                target_date, delivery_through, latest_intent, latest_sentiment, keywords,
                urgency, insight_summary, next_followup_at,
                message_count, inbound_count, outbound_count, last_interaction_at
            )
            VALUES (%s, 'whatsapp', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (contact_id) DO UPDATE SET
                score = EXCLUDED.score,
                followup_plan = EXCLUDED.followup_plan,
                product_interest = COALESCE(EXCLUDED.product_interest, leads.product_interest),
                service_needed = COALESCE(EXCLUDED.service_needed, leads.service_needed),
                client_name = COALESCE(EXCLUDED.client_name, leads.client_name),
                sender_name = COALESCE(EXCLUDED.sender_name, leads.sender_name),
                quantity = COALESCE(EXCLUDED.quantity, leads.quantity),
                order_size = COALESCE(EXCLUDED.order_size, leads.order_size),
                rate = COALESCE(EXCLUDED.rate, leads.rate),
                quality = COALESCE(EXCLUDED.quality, leads.quality),
                target_date = COALESCE(EXCLUDED.target_date, leads.target_date),
                delivery_through = COALESCE(EXCLUDED.delivery_through, leads.delivery_through),
                latest_intent = EXCLUDED.latest_intent,
                latest_sentiment = EXCLUDED.latest_sentiment,
                keywords = EXCLUDED.keywords,
                urgency = EXCLUDED.urgency,
                insight_summary = EXCLUDED.insight_summary,
                next_followup_at = EXCLUDED.next_followup_at,
                message_count = EXCLUDED.message_count,
                inbound_count = EXCLUDED.inbound_count,
                outbound_count = EXCLUDED.outbound_count,
                last_interaction_at = EXCLUDED.last_interaction_at,
                updated_at = NOW()
            """,
            (
                contact_id,
                score,
                plan,
                analysis.product_interest or service_needed,
                service_needed,
                client_name,
                sender_name,
                quantity_val,
                order_size_val,
                rate_val,
                quality_val,
                target_date_val,
                delivery_val,
                analysis.intent,
                analysis.sentiment,
                analysis.keywords,
                analysis.urgency,
                analysis.summary,
                next_followup_at,
                total_cnt,
                in_cnt,
                out_cnt,
                last_at,
            ),
        )
        await cur.execute(
            """
            INSERT INTO text_analyses (
                message_id, contact_id, intent, sentiment, keywords,
                product_interest, summary, urgency, lead_score
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (message_id) DO UPDATE SET
                intent = EXCLUDED.intent,
                sentiment = EXCLUDED.sentiment,
                keywords = EXCLUDED.keywords,
                product_interest = EXCLUDED.product_interest,
                summary = EXCLUDED.summary,
                urgency = EXCLUDED.urgency,
                lead_score = EXCLUDED.lead_score
            """,
            (
                str(thread[-1]["id"]),
                contact_id,
                analysis.intent,
                analysis.sentiment,
                analysis.keywords,
                analysis.product_interest,
                analysis.summary,
                analysis.urgency,
                score,
            ),
        )

    last_sent = _to_utc_datetime(thread[-1].get("sent_at"))
    recent = bool(last_sent and (datetime.now(timezone.utc) - last_sent) < timedelta(hours=24))
    if score == "Hot" and previous != "Hot" and recent:
        await notify_n8n(
            "webhook/owner-alert",
            {
                "reason": "hot_lead",
                "score": score,
                "intent": analysis.intent,
                "message_preview": customer[-1][:240],
            },
        )

    if settings.google_sheet_auto_sync_enabled and settings.google_sheet_id.strip():
        try:
            await record_analysis_metrics(
                conn,
                analysis_ms=(time.perf_counter() - t0) * 1000.0,
                phone=str(contact_row.get("phone") or ""),
                score=score,
                service_needed=str(service_needed or "Inquiry"),
                message_preview=combined_customer_text[:120],
                source="worker_marketing",
            )
            await conn.commit()
            await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=False)
        except Exception as exc:
            logger.warning("Google Sheet immediate sync skipped: %s", exc)

    if settings.excel_sync_enabled:
        try:
            latest_msg = thread[-1]
            upsert_lead_entry_to_excel(
                lead_row={
                    "score": score,
                    "client_name": client_name,
                    "sender_name": sender_name,
                    "phone": contact_row.get("phone"),
                    "order_quantity": quantity_val,
                    "rate": rate_val,
                    "quality": quality_val,
                    "time_due": target_date_val,
                    "order_size": order_size_val,
                    "service_needed": service_needed,
                    "delivery_through": delivery_val,
                    "urgency": analysis.urgency,
                    "intent": analysis.intent,
                    "insight_summary": analysis.summary,
                    "last_message": latest_msg.get("body") or "",
                },
                message_row={
                    "message_id": str(latest_msg.get("wamid") or latest_msg.get("id") or ""),
                    "body": latest_msg.get("body") or "",
                    "direction": latest_msg.get("direction") or "inbound",
                    "raw_type": latest_msg.get("raw_type") or "text",
                    "sent_at": latest_msg.get("sent_at"),
                },
            )
        except Exception as exc:
            logger.warning("Local Excel lead sync skipped: %s", exc)

        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT m.id
                FROM messages m
                LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
                WHERE m.contact_id = %s
                  AND COALESCE(ems.status, m.excel_sync_status, 'pending') = 'pending'
                ORDER BY m.sent_at ASC LIMIT 20
                """,
                (contact_id,),
            )
            pending_msgs = await cur.fetchall()
        for pm in pending_msgs:
            await _enqueue_job(conn, "sync_excel_message", {"message_id": str(pm["id"])})


async def _process_send_message(conn: Any, payload: dict[str, Any]) -> None:
    _, observe_only, _ = await get_runtime_mode(conn)
    if observe_only or settings.manual_chat_only:
        logger.info("Manual-chat/observe mode active; ignoring send_message job.")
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
    client = get_whatsapp_client()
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
            RETURNING id
            """,
            (wamid, str(draft["contact_id"]), final_text),
        )
        out_msg = await cur.fetchone()
        await cur.execute(
            """
            INSERT INTO auto_reply_log (contact_id, draft_id, idempotency_key, provider_wamid)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (str(draft["contact_id"]), draft_id, idem_key, wamid),
        )
    if out_msg and settings.excel_sync_enabled:
        await _enqueue_job(conn, "sync_excel", {"message_id": str(out_msg["id"])})


async def _update_excel_sync_state(
    conn: Any,
    *,
    message_id: str,
    status: str,
    increment_attempt: bool = False,
    last_error: str | None = None,
    row_index: int | None = None,
    synced: bool = False,
) -> None:
    """Keep both `excel_message_sync` and `messages` Excel tracking columns in lockstep."""
    async with conn.cursor() as cur:
        if synced:
            await cur.execute(
                """
                UPDATE messages
                SET excel_sync_status = 'synced',
                    excel_sync_attempts = excel_sync_attempts + 1,
                    excel_synced_at = NOW(),
                    excel_last_error = NULL,
                    excel_row_index = %s
                WHERE id = %s
                """,
                (row_index, message_id),
            )
            await cur.execute(
                """
                INSERT INTO excel_message_sync (message_id, status, attempts, row_index, synced_at, last_error, updated_at)
                VALUES (%s, 'synced', 1, %s, NOW(), NULL, NOW())
                ON CONFLICT (message_id) DO UPDATE SET
                    status = 'synced',
                    attempts = excel_message_sync.attempts + 1,
                    row_index = EXCLUDED.row_index,
                    synced_at = NOW(),
                    last_error = NULL,
                    updated_at = NOW()
                """,
                (message_id, row_index),
            )
            return

        attempt_delta = 1 if increment_attempt else 0
        await cur.execute(
            """
            UPDATE messages
            SET excel_sync_status = %s,
                excel_sync_attempts = excel_sync_attempts + %s,
                excel_last_error = %s
            WHERE id = %s
            """,
            (status, attempt_delta, last_error, message_id),
        )
        await cur.execute(
            """
            INSERT INTO excel_message_sync (message_id, status, attempts, last_error, updated_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (message_id) DO UPDATE SET
                status = EXCLUDED.status,
                attempts = excel_message_sync.attempts + %s,
                last_error = EXCLUDED.last_error,
                updated_at = NOW()
            """,
            (message_id, status, attempt_delta, last_error, attempt_delta),
        )


async def _process_sync_excel(conn: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Append a stored WhatsApp message row to Excel Online (`WhatsAppMessages` table)."""
    message_id = str(payload.get("message_id") or "")
    if not message_id:
        return {"status": "skipped", "reason": "missing_message_id"}

    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT m.id, m.wamid, m.body, m.raw_type, m.direction, m.sent_at,
                   COALESCE(ems.status, m.excel_sync_status, 'pending') AS excel_sync_status,
                   c.name AS customer_name, c.phone AS phone_number,
                   COALESCE(l.score, 'Cold') AS lead_score
            FROM messages m
            JOIN contacts c ON c.id = m.contact_id
            LEFT JOIN leads l ON l.contact_id = c.id
            LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
            WHERE m.id = %s
            """,
            (message_id,),
        )
        row = await cur.fetchone()

    if not row:
        return {"status": "skipped", "reason": "message_not_found"}

    if row.get("excel_sync_status") == "synced":
        return {"status": "synced", "deduplicated": True}

    if not settings.excel_sync_enabled:
        await _update_excel_sync_state(conn, message_id=message_id, status="skipped")
        return {"status": "skipped", "reason": "excel_sync_disabled"}

    conn_state = await excel_online_service.is_connected_db()
    if not conn_state["connected"]:
        await _update_excel_sync_state(
            conn,
            message_id=message_id,
            status="pending",
            last_error="Microsoft Excel Online not authorized yet (configure EXCEL_CLIENT_ID & complete Microsoft sign-in).",
        )
        return {"status": "pending", "reason": "Microsoft OAuth not yet connected"}

    unique_msg_key = str(row.get("wamid") or row["id"])
    sent_val = row.get("sent_at")
    if isinstance(sent_val, datetime):
        if sent_val.tzinfo is None:
            sent_val = sent_val.replace(tzinfo=timezone.utc)
        received_iso = sent_val.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        received_iso = str(sent_val or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    try:
        res = await excel_online_service.append_message_row(
            message_id=unique_msg_key,
            customer_name=str(row.get("customer_name") or row.get("phone_number") or "Customer"),
            phone_number=str(row.get("phone_number") or ""),
            message_body=str(row.get("body") or ""),
            message_type=str(row.get("raw_type") or "text"),
            direction=str(row.get("direction") or "inbound"),
            received_at=received_iso,
            lead_score=str(row.get("lead_score") or "Cold"),
        )
    except ExcelPersonalAccountError as exc:
        await _update_excel_sync_state(
            conn,
            message_id=message_id,
            status="failed",
            increment_attempt=True,
            last_error=str(exc)[:1000],
        )
        return {"status": "failed", "reason": str(exc)}
    except Exception as exc:
        await _update_excel_sync_state(
            conn,
            message_id=message_id,
            status="failed",
            increment_attempt=True,
            last_error=str(exc)[:1000],
        )
        await conn.commit()
        raise

    await _update_excel_sync_state(
        conn,
        message_id=message_id,
        status="synced",
        increment_attempt=True,
        row_index=res.get("index"),
        synced=True,
    )
    return {"status": "synced", "row_index": res.get("index")}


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

    if job_type == "analyze_marketing":
        await _process_analyze_marketing(conn, payload)
    elif job_type == "route_event":
        await _process_route_event(conn, payload)
    elif job_type == "generate_reply":
        await _process_generate_reply(conn, payload)
    elif job_type == "send_message":
        await _process_send_message(conn, payload)
    elif job_type in ("sync_excel", "sync_excel_message"):
        await _process_sync_excel(conn, payload)
    elif job_type == "daily_digest":
        await _process_daily_digest(conn, payload)
    else:
        raise ValueError(f"Unknown job type: {job_type}")


async def _maybe_catchup_openwa(last_sync_at: float, interval_seconds: float = 12.0) -> float:
    import time
    from app.services.openwa import OpenWAClient
    from app.services.openwa_sync import ensure_direct_smartlead_webhook, sync_openwa_recent_messages

    if not settings.openwa_api_key.strip():
        return last_sync_at
    now = time.monotonic()
    if last_sync_at > 0 and (now - last_sync_at) < interval_seconds:
        return last_sync_at

    is_first = last_sync_at == 0.0
    try:
        client = OpenWAClient()
        sid = await client.resolve_session_id()
        await ensure_direct_smartlead_webhook(client, sid)
        async with pool.connection() as conn:
            res = await sync_openwa_recent_messages(
                conn,
                chat_limit=20 if is_first else 6,
                messages_per_chat=25 if is_first else 12,
                analyze=True,
                max_age_days=14,
                only_changed=not is_first,
                redrive_failures=is_first,
                live_recent_cutoff_hours=24,
                client=client,
            )
            if res.get("messages_inserted") or res.get("contacts_repaired"):
                logger.info(
                    "OpenWA catch-up sync: %s inserted, %s repaired",
                    res.get("messages_inserted", 0),
                    res.get("contacts_repaired", 0),
                )
    except Exception as exc:
        logger.debug("OpenWA catch-up sync cycle skipped: %s", type(exc).__name__)
    return now


async def _maybe_daily_sheet_rollover(last_check_at: float, interval_seconds: float = 60.0) -> float:
    import time
    from app.services.sheet_verification import ensure_daily_rollover_if_due

    now = time.monotonic()
    if last_check_at > 0 and (now - last_check_at) < interval_seconds:
        return last_check_at
    try:
        async with pool.connection() as conn:
            res = await ensure_daily_rollover_if_due(conn)
            if res.get("rolled_over"):
                diff = res.get("diff") or {}
                logger.info(
                    "Daily Google Sheet verification rollover complete: old=%s (%s leads) -> new=%s (%s leads)",
                    diff.get("old_date"),
                    diff.get("old_lead_count", 0),
                    diff.get("new_date"),
                    diff.get("new_lead_count", 0),
                )
    except Exception as exc:
        logger.debug("Daily sheet rollover check skipped: %s", type(exc).__name__)
    return now


async def _maybe_sync_google_sheet(last_sync_at: float) -> float:
    import time

    if not settings.google_sheet_auto_sync_enabled or not settings.google_sheet_id.strip():
        return last_sync_at
    interval_seconds = float(settings.effective_sheet_sync_interval)
    now = time.monotonic()
    if last_sync_at > 0 and (now - last_sync_at) < interval_seconds:
        return last_sync_at
    try:
        async with pool.connection() as conn:
            res = await sync_google_sheet_bidirectional(conn, force_push=False, pull_edits=True)
            if res.get("sheet_edits_applied") or res.get("status") == "synced":
                logger.info(
                    "Google Sheet 2-way sync (%s): %s leads, %s messages, %s sheet edits pulled",
                    res.get("transport"),
                    res.get("rows_synced", 0),
                    res.get("messages_synced", 0),
                    res.get("sheet_edits_applied", 0),
                )
    except Exception as exc:
        logger.debug("Google Sheet sync cycle skipped: %s", type(exc).__name__)
    return now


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
    last_openwa_sync = 0.0
    last_daily_rollover = 0.0
    last_sheet_sync = 0.0
    try:
        while True:
            refresh_settings_if_env_changed()
            last_openwa_sync = await _maybe_catchup_openwa(last_openwa_sync)
            last_daily_rollover = await _maybe_daily_sheet_rollover(last_daily_rollover)
            last_sheet_sync = await _maybe_sync_google_sheet(last_sheet_sync)
            job = None
            try:
                async with pool.connection() as conn:
                    job = await _claim_next_job(conn)
                    await conn.commit()
            except Exception as exc:
                if "locked" in str(exc).lower():
                    logger.warning("Transient SQLite lock while claiming job; retrying shortly.")
                    await asyncio.sleep(1.0)
                    continue
                raise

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
