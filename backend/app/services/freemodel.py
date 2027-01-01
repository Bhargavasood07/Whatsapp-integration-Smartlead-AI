"""Native & Cloud execution bridge for the FreeModel 'WhatsApp lead pipeline' (w0my9y5851b07p4pul)."""

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from google.genai import types
from pydantic import BaseModel, Field

from app.config import settings
from app.db import pool
from app.services.gemini import gemini_service
from app.services.scoring import followup_plan_for
from app.services.sheets import notify_n8n
from app.services.whapi import get_whatsapp_client

logger = logging.getLogger(__name__)

BLUEPRINT_PATH = Path(__file__).resolve().parents[1] / "workflows" / "whatsapp-lead-pipeline.json"


class FreeModelCloudError(RuntimeError):
    """Raised when FreeModel cloud webhook execution fails."""


class _Node2ScoreDraft(BaseModel):
    temperature: str = Field(default="warm")
    intent: str = Field(default="general enquiry")
    reason: str = Field(default="Customer reached out on WhatsApp.")
    reply: str = Field(default="Hello! Thank you for contacting O-Mission Crafting. How can we help you today?")


def load_blueprint() -> dict[str, Any]:
    return json.loads(BLUEPRINT_PATH.read_text(encoding="utf-8"))


def extract_graph_summary(blueprint: dict[str, Any] | None = None) -> dict[str, Any]:
    bp = blueprint or load_blueprint()
    graph = bp.get("graph") or {}
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    elements = [n for n in nodes if n.get("kind") == "el"]
    groups = [n for n in nodes if n.get("kind") == "group"]
    b_ids = {"n10", "n11", "n12", "n24", "n14", "n15"}
    pipeline_a = [n for n in elements if n.get("id") not in b_ids]
    pipeline_b = [n for n in elements if n.get("id") in b_ids]
    return {
        "name": bp.get("name", "WhatsApp lead pipeline"),
        "format": bp.get("format", "freemodel-workflow"),
        "total_elements": len(elements),
        "total_groups": len(groups),
        "total_edges": len(edges),
        "pipeline_a_steps": [
            {"id": n.get("id"), "el": n.get("el"), "name": n.get("name")} for n in pipeline_a
        ],
        "pipeline_b_steps": [
            {"id": n.get("id"), "el": n.get("el"), "name": n.get("name")} for n in pipeline_b
        ],
    }


def _clean_text(val: Any, fallback: str = "") -> str:
    txt = re.sub(r"\s+", " ", str("" if val is None else val)).strip()
    return txt or fallback


def _canonical_phone(raw: str) -> str:
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if len(digits) >= 7:
        return f"+{digits}"
    return (raw or "").strip() or "unknown"


def _deterministic_node2(name: str, text: str) -> dict[str, str]:
    lower = (text or "").lower()
    display = name.strip() or "there"
    hot_terms = (
        "buy",
        "order",
        "pay",
        "upi",
        "confirm",
        "price",
        "cost",
        "quote",
        "quotation",
        "stock",
        "deliver",
        "delivery",
        "urgent",
        "refund",
        "damaged",
        "bulk",
    )
    warm_terms = (
        "custom",
        "customise",
        "customize",
        "catalog",
        "details",
        "options",
        "available",
        "hamper",
        "box",
        "rate",
        "interest",
    )
    if any(w in lower for w in hot_terms):
        temp = "hot"
        intent = "ready to buy or pricing"
        reason = "Customer asked about pricing, delivery, order, or product availability."
        reply = (
            f"Hi {display}! Thank you for reaching out to O-Mission Crafting. "
            "Could you share your quantity and preferred delivery date so our team can share exact pricing and availability shortly?"
        )
    elif any(w in lower for w in warm_terms):
        temp = "warm"
        intent = "product details enquiry"
        reason = "Customer is interested and asking about custom product options."
        reply = (
            f"Hello {display}! Thanks for writing to O-Mission Crafting. "
            "We would love to help — please let us know which box or hamper style you prefer and our team will share details shortly."
        )
    else:
        temp = "cold"
        intent = "initial greeting enquiry"
        reason = "General greeting or browsing inquiry without specific purchase signals."
        reply = (
            f"Hi {display}! Welcome to O-Mission Crafting. "
            "Let us know what custom gift boxes or hampers you are looking for today!"
        )
    words = reply.split()
    if len(words) > 58:
        reply = " ".join(words[:58]) + "..."
    return {"temperature": temp, "intent": intent, "reason": reason, "reply": reply}


async def score_and_draft_n2(name: str, phone: str, text: str) -> dict[str, str]:
    """Execute node `n2` using Gemini when configured, or deterministic fallback matching `n2` prompt."""
    if not settings.gemini_api_key:
        return _deterministic_node2(name, text)

    prompt = (
        "A customer writes on my WhatsApp business number.\n"
        f"Name: {name}\n"
        f"Number: {phone}\n"
        f"Message: {text}\n\n"
        "Score this lead:\n"
        "- hot: ready to buy, asks price, stock, delivery or a specific product\n"
        "- warm: interested, asks questions, not ready to buy yet\n"
        "- cold: greeting, spam, or no interest\n\n"
        "Write a short polite reply to the customer in the same language they wrote in, under 60 words, "
        "no price or promise I did not give.\n"
        "Answer with JSON: temperature (hot|warm|cold), intent (3 to 5 words), reason (one short sentence), reply."
    )
    try:
        client = gemini_service._get_client()

        def _call() -> _Node2ScoreDraft:
            resp = client.models.generate_content(
                model=settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=_Node2ScoreDraft,
                    temperature=0.1,
                ),
            )
            if isinstance(getattr(resp, "parsed", None), _Node2ScoreDraft):
                return resp.parsed
            return _Node2ScoreDraft.model_validate_json(resp.text)

        parsed = await asyncio.to_thread(_call)
        temp = parsed.temperature.strip().lower()
        if temp not in ("hot", "warm", "cold"):
            temp = "warm"
        return {
            "temperature": temp,
            "intent": _clean_text(parsed.intent, "general enquiry").lower(),
            "reason": _clean_text(parsed.reason, "Analyzed incoming customer inquiry."),
            "reply": _clean_text(parsed.reply, _deterministic_node2(name, text)["reply"]),
        }
    except Exception as exc:
        logger.warning("Gemini n2 step failed (%s); falling back to deterministic n2 scorer.", type(exc).__name__)
        return _deterministic_node2(name, text)


async def trigger_cloud_workflow(
    *,
    from_phone: str,
    name: str,
    text: str,
    msg_type: str = "text",
    message_id: str | None = None,
) -> dict[str, Any]:
    """Call POST https://hooks.freemodel.in/v1/workflows/{id}/run?wait=1."""
    if not settings.freemodel_api_key:
        raise FreeModelCloudError("FREEMODEL_API_KEY is not configured.")
    base = settings.freemodel_base_url.rstrip("/")
    wf_id = settings.freemodel_workflow_id.strip() or "w0my9y5851b07p4pul"
    url = f"{base}/workflows/{wf_id}/run"
    payload = {
        "from": from_phone,
        "name": name,
        "text": text,
        "type": msg_type,
        "message_id": message_id or f"wamid.fm.{uuid.uuid4().hex[:10]}",
    }
    headers = {
        "Authorization": f"Bearer {settings.freemodel_api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(url, params={"wait": "1"}, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise FreeModelCloudError(
                    f"FreeModel Cloud HTTP {resp.status_code}: {resp.text[:300]}"
                )
            return resp.json() if resp.content else {"status": "accepted"}
    except httpx.HTTPError as exc:
        raise FreeModelCloudError(f"FreeModel Cloud transport error: {exc}") from exc


async def execute_inbound_workflow(
    conn: Any,
    *,
    from_phone: str,
    name: str,
    text: str,
    raw_type: str = "text",
    external_wamid: str | None = None,
) -> dict[str, Any]:
    """Run FreeModel Pipeline A (native DB execution and/or FreeModel cloud bridge)."""
    mode = (settings.freemodel_execution_mode or "native").strip().lower()
    clean_phone = _canonical_phone(from_phone)
    clean_name = _clean_text(name, "WhatsApp customer")
    clean_msg = _clean_text(text, "-")[:4000]
    wamid = external_wamid or f"wamid.fm.{uuid.uuid4().hex[:12]}"

    cloud_result: dict[str, Any] | None = None
    if mode == "cloud":
        cloud_result = await trigger_cloud_workflow(
            from_phone=clean_phone,
            name=clean_name,
            text=clean_msg,
            msg_type=raw_type,
            message_id=wamid,
        )
        return {
            "execution_mode": "cloud",
            "workflow_id": settings.freemodel_workflow_id,
            "cloud_response": cloud_result,
            "trace": [{"node": "cloud", "name": "FreeModel Cloud Run API", "status": "completed"}],
        }

    # Execute Pipeline A natively (also used by 'hybrid' before forwarding)
    n2 = await score_and_draft_n2(clean_name, clean_phone, clean_msg)
    now = datetime.now(timezone.utc)
    now_label = now.strftime("%d %b %Y, %H:%M")

    # n18 preparation logic
    temp = n2["temperature"]
    score = "Hot" if temp == "hot" else ("Warm" if temp == "warm" else "Cold")
    urgency = "high" if score == "Hot" else ("medium" if score == "Warm" else "low")
    sentiment = "urgent" if score == "Hot" else ("positive" if score == "Warm" else "neutral")
    summary = _clean_text(n2["reason"], "-")[:500]
    intent = _clean_text(n2["intent"], "other").lower()[:80]
    plan = followup_plan_for(score)
    next_fu = now if score == "Hot" else (now + timedelta(hours=20) if score == "Warm" else now + timedelta(days=3))
    kws = [w for w in re.findall(r"[a-z]{4,}", f"{intent} {clean_msg}".lower()) if w not in ("what", "with", "this", "that", "your", "please")][:5]

    async with conn.cursor() as cur:
        # n19 step 1: upsert contact
        await cur.execute(
            """
            INSERT INTO contacts (phone, name, last_inbound_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (phone) DO UPDATE SET
                name = COALESCE(NULLIF(EXCLUDED.name, ''), contacts.name),
                last_inbound_at = GREATEST(COALESCE(contacts.last_inbound_at, NOW()), NOW()),
                updated_at = NOW()
            RETURNING id
            """,
            (clean_phone, clean_name),
        )
        contact_id = str((await cur.fetchone())["id"])

        # n19 step 2: insert message
        await cur.execute(
            """
            INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, delivery_status, sent_at)
            VALUES (%s, %s, 'inbound', 'live', %s, %s, 'received', NOW())
            ON CONFLICT (wamid) DO NOTHING
            RETURNING id
            """,
            (wamid, contact_id, clean_msg, raw_type),
        )
        msg_row = await cur.fetchone()
        if not msg_row:
            await cur.execute("SELECT id FROM messages WHERE wamid = %s", (wamid,))
            msg_row = await cur.fetchone()
        message_id = str(msg_row["id"])

        await cur.execute(
            """
            SELECT
                COUNT(*) AS total_cnt,
                SUM(CASE WHEN direction = 'inbound' THEN 1 ELSE 0 END) AS in_cnt,
                SUM(CASE WHEN direction = 'outbound' THEN 1 ELSE 0 END) AS out_cnt
            FROM messages WHERE contact_id = %s
            """,
            (contact_id,),
        )
        counts = await cur.fetchone() or {}
        total_cnt = int(counts.get("total_cnt") or 1)
        in_cnt = int(counts.get("in_cnt") or 1)
        out_cnt = int(counts.get("out_cnt") or 0)

        # n19 step 3: upsert lead
        await cur.execute(
            """
            INSERT INTO leads (
                contact_id, source, score, followup_plan, latest_intent, latest_sentiment,
                keywords, urgency, insight_summary, notes, message_count, inbound_count,
                outbound_count, last_interaction_at, next_followup_at
            )
            VALUES (%s, 'freemodel', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), %s)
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
                    ELSE leads.followup_plan
                END,
                latest_intent = EXCLUDED.latest_intent,
                latest_sentiment = EXCLUDED.latest_sentiment,
                keywords = EXCLUDED.keywords,
                urgency = EXCLUDED.urgency,
                insight_summary = EXCLUDED.insight_summary,
                notes = COALESCE(NULLIF(leads.notes, ''), EXCLUDED.notes),
                message_count = EXCLUDED.message_count,
                inbound_count = EXCLUDED.inbound_count,
                outbound_count = EXCLUDED.outbound_count,
                last_interaction_at = NOW(),
                updated_at = NOW()
            """,
            (
                contact_id,
                score,
                plan,
                intent,
                sentiment,
                kws,
                urgency,
                summary,
                summary,
                total_cnt,
                in_cnt,
                out_cnt,
                next_fu,
            ),
        )

        # Text analysis audit record
        await cur.execute(
            """
            INSERT INTO text_analyses (
                message_id, contact_id, intent, sentiment, keywords, summary, urgency, confidence, lead_score
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 0.90, %s)
            ON CONFLICT (message_id) DO UPDATE SET
                intent = EXCLUDED.intent,
                sentiment = EXCLUDED.sentiment,
                keywords = EXCLUDED.keywords,
                summary = EXCLUDED.summary,
                urgency = EXCLUDED.urgency,
                lead_score = EXCLUDED.lead_score
            """,
            (message_id, contact_id, intent, sentiment, kws, summary, urgency, score),
        )

        # n7 approval draft entry
        await cur.execute(
            """
            INSERT INTO drafts (
                message_id, contact_id, text, intent, confidence, needs_human, action, status
            )
            VALUES (%s, %s, %s, %s, 0.90, TRUE, 'draft', 'pending')
            ON CONFLICT (message_id) WHERE message_id IS NOT NULL DO NOTHING
            RETURNING id
            """,
            (message_id, contact_id, n2["reply"], intent),
        )
        draft_row = await cur.fetchone()
        if not draft_row:
            await cur.execute("SELECT id FROM drafts WHERE message_id = %s", (message_id,))
            draft_row = await cur.fetchone()
        draft_id = str(draft_row["id"])

        event_payload = {
            "source": "freemodel_workflow",
            "workflow_id": settings.freemodel_workflow_id,
            "from": clean_phone,
            "score": score,
            "intent": intent,
            "draft_id": draft_id,
        }
        await cur.execute(
            "INSERT INTO events (id, type, raw) VALUES (%s, 'freemodel.inbound.run', %s) ON CONFLICT (id) DO NOTHING",
            (f"fm_{wamid}", json.dumps(event_payload)),
        )

    hot_alert = score == "Hot"
    if hot_alert:
        await notify_n8n(
            "webhook/owner-alert",
            {
                "reason": "freemodel_hot_lead",
                "score": score,
                "intent": intent,
                "contact_name": clean_name,
                "phone": clean_phone,
                "summary": summary,
            },
        )

    cloud_error: str | None = None
    if mode == "hybrid" and settings.freemodel_api_key:
        try:
            cloud_result = await trigger_cloud_workflow(
                from_phone=clean_phone,
                name=clean_name,
                text=clean_msg,
                msg_type=raw_type,
                message_id=wamid,
            )
        except FreeModelCloudError as exc:
            cloud_error = str(exc)

    trace = [
        {"node": "n1", "name": "Customer writes on WhatsApp", "status": "completed", "detail": clean_phone},
        {"node": "n2", "name": "Score the lead and draft the reply", "status": "completed", "detail": f"{score} ({intent})"},
        {"node": "n16", "name": "Today's date", "status": "completed", "detail": now_label},
        {"node": "n18", "name": "Prepare the lead for my website", "status": "completed", "detail": score},
        {"node": "n19", "name": "Save the lead on my website", "status": "completed", "detail": f"contact={contact_id[:8]}..."},
        {"node": "n5", "name": "Is this a hot lead?", "status": "completed", "detail": "true -> n6" if hot_alert else "false -> n7"},
    ]
    if hot_alert:
        trace.append({"node": "n6", "name": "Tell me at once about the hot lead", "status": "completed", "detail": "Urgent alert logged"})
    trace.append({"node": "n7", "name": "Ask me before sending the reply", "status": "waiting_approval", "detail": f"draft={draft_id[:8]}..."})

    return {
        "execution_mode": mode,
        "workflow_id": settings.freemodel_workflow_id,
        "contact_id": contact_id,
        "message_id": message_id,
        "draft_id": draft_id,
        "wamid": wamid,
        "score": score,
        "urgency": urgency,
        "intent": intent,
        "reason": summary,
        "draft_reply": n2["reply"],
        "hot_alert_triggered": hot_alert,
        "waiting_approval": True,
        "cloud_response": cloud_result,
        "cloud_error": cloud_error,
        "trace": trace,
    }


async def resolve_approval_branch(
    conn: Any,
    *,
    draft_id: str,
    approve: bool,
    edited_reply: str | None = None,
) -> dict[str, Any]:
    """Execute `n7.o0` (n8 -> n9 -> n20 -> n21) or `n7.o1` (n17 -> n22 -> n23)."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT d.id, d.message_id, d.contact_id, d.text, d.intent, d.status,
                   c.phone, c.name, c.opted_out
            FROM drafts d
            JOIN contacts c ON c.id = d.contact_id
            WHERE d.id = %s
            """,
            (draft_id,),
        )
        draft = await cur.fetchone()
        if not draft:
            raise LookupError("Draft not found")

    if not approve:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE drafts SET status = 'rejected' WHERE id = %s",
                (draft_id,),
            )
            await cur.execute(
                "UPDATE leads SET followup_status = 'completed', updated_at = NOW() WHERE contact_id = %s",
                (str(draft["contact_id"]),),
            )
        return {
            "status": "rejected",
            "branch": "n7.o1",
            "draft_id": draft_id,
            "trace": ["n7.o1", "n17 (Mark not replied)", "n22 (Prepare skipped)", "n23 (Save rejected draft)"],
        }

    final_reply = _clean_text(edited_reply or draft["text"])
    if not final_reply:
        raise ValueError("Reply text cannot be empty.")

    client = get_whatsapp_client()
    send_res = await client.send_text(
        to_phone=draft["phone"],
        body=final_reply,
        external_id=f"fm_draft:{draft_id}",
    )
    wamid = str(send_res.get("wamid") or send_res.get("id") or f"wamid.fm.out.{uuid.uuid4().hex[:8]}")

    async with conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE drafts
            SET status = 'sent', edited_text = %s, provider_wamid = %s,
                approved_at = NOW(), sent_at = NOW()
            WHERE id = %s
            """,
            (edited_reply.strip() if edited_reply else None, wamid, draft_id),
        )
        await cur.execute(
            """
            INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, delivery_status, sent_at)
            VALUES (%s, %s, 'outbound', 'live', %s, 'text', 'sent', NOW())
            ON CONFLICT (wamid) DO NOTHING
            """,
            (wamid, str(draft["contact_id"]), final_reply),
        )
        await cur.execute(
            """
            UPDATE leads
            SET message_count = message_count + 1,
                outbound_count = outbound_count + 1,
                followup_status = 'scheduled',
                last_interaction_at = NOW(),
                updated_at = NOW()
            WHERE contact_id = %s
            """,
            (str(draft["contact_id"]),),
        )

    return {
        "status": "sent",
        "branch": "n7.o0",
        "draft_id": draft_id,
        "provider_wamid": wamid,
        "demo": bool(send_res.get("demo", False)),
        "trace": ["n7.o0", "n8 (Send on WhatsApp)", "n9 (Mark replied)", "n20 (Prepare sent)", "n21 (Save sent message)"],
    }


async def run_waiting_leads_digest(conn: Any, older_than_hours: int = 0) -> dict[str, Any]:
    """Execute FreeModel Pipeline B (`n10 -> n11 -> n12 -> n24 -> n14 -> n15`)."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(0, older_than_hours))
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT c.phone, c.name, l.score, l.followup_status, l.last_interaction_at,
                   (
                       SELECT m.body FROM messages m
                       WHERE m.contact_id = c.id
                       ORDER BY m.sent_at DESC LIMIT 1
                   ) AS last_message
            FROM leads l
            JOIN contacts c ON c.id = l.contact_id
            WHERE l.followup_status IN ('pending', 'overdue')
              AND l.stage NOT IN ('Converted', 'Lost')
              AND COALESCE(l.last_interaction_at, l.updated_at) <= %s
            ORDER BY CASE l.score WHEN 'Hot' THEN 1 WHEN 'Warm' THEN 2 ELSE 3 END,
                     COALESCE(l.last_interaction_at, l.updated_at) ASC
            LIMIT 1000
            """,
            (cutoff,),
        )
        rows = await cur.fetchall()

    # n24 deduplication by Phone
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for row in rows:
        phone = str(row.get("phone") or "").strip()
        if not phone or phone in seen:
            continue
        seen.add(phone)
        items.append(
            {
                "Phone": phone,
                "Name": row.get("name") or "",
                "Score": row.get("score") or "Cold",
                "Status": row.get("followup_status") or "pending",
                "Last message": (row.get("last_message") or "")[:180],
            }
        )

    title = f"Still waiting for an answer: {len(items)}"
    return {
        "workflow_id": settings.freemodel_workflow_id,
        "cutoff_at": cutoff.isoformat(),
        "count": len(items),
        "alert_title": title,
        "items": items,
        "trace": ["n10 (Schedule)", "n11 (Cutoff date)", "n12 (Find waiting rows)", "n24 (Dedupe by Phone)", "n14 (Aggregate)", "n15 (Digest Alert)"],
    }
