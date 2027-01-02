"""Google Sheets CRM two-way sync, live analysis, and n8n webhook notification service."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any

import httpx

from app.config import settings
from app.services.lead_extractor import extract_lead_order_fields
from app.services.order_router import build_order_label, pick_order_target, upsert_contact_order_lead
from app.services.scoring import followup_plan_for
from app.services.workspaces import (
    current_workspace_email,
    scoped_setting_key,
    workspace_setting,
)

logger = logging.getLogger(__name__)

_SHEET_SYNC_LOCK = asyncio.Lock()

SHEET_LEAD_HEADERS: tuple[str, ...] = (
    "Lead ID",
    "Lead Score",
    "Client Name",
    "Sender Name",
    "Phone Number",
    "Order Quantity",
    "Rate",
    "Quality",
    "Time Due",
    "Size of Order",
    "Service Needed",
    "Delivery Through",
    "Stage",
    "Urgency",
    "Intent",
    "Follow-up Status",
    "Summary / Notes",
    "Last Message",
    "Updated At",
    "Order List",
)

SHEET_MESSAGE_HEADERS: tuple[str, ...] = (
    "Message ID",
    "Customer Name",
    "Phone Number",
    "Message",
    "Message Type",
    "Direction",
    "Received At",
    "Lead Score",
    "Order Quantity",
    "Rate",
    "Quality",
    "Time Due",
    "Size of Order",
    "Service Needed",
    "Delivery Through",
    "Sync Status",
)

SHEET_ANALYTICS_HEADERS: tuple[str, ...] = ("Metric", "Value", "Detail")

# Backward compatibility export for legacy callers
SHEET_HEADERS = list(SHEET_LEAD_HEADERS)

_EDITABLE_SHEET_TO_DB: dict[str, tuple[str, str | None]] = {
    "Lead Score": ("score", "score"),
    "Client Name": ("client_name", None),
    "Sender Name": ("sender_name", None),
    "Order Quantity": ("quantity", None),
    "Rate": ("rate", None),
    "Quality": ("quality", None),
    "Time Due": ("target_date", None),
    "Size of Order": ("order_size", None),
    "Service Needed": ("service_needed", None),
    "Delivery Through": ("delivery_through", None),
    "Stage": ("stage", "stage"),
    "Follow-up Status": ("followup_status", "followup_status"),
    "Summary / Notes": ("notes", None),
}

_VALID_SCORES = {"Hot", "Warm", "Cold"}
_VALID_STAGES = {"Interested", "Negotiating", "Converted", "Lost"}
_VALID_FOLLOWUPS = {"pending", "scheduled", "completed", "overdue"}
_SHEET_ID_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9-_]+)")


def extract_google_sheet_id(raw: str) -> str:
    """Extract spreadsheet ID from a Google Sheets URL or return trimmed ID."""
    val = (raw or "").strip()
    if not val:
        return ""
    m = _SHEET_ID_RE.search(val)
    if m:
        return m.group(1)
    return val


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    txt = str(val).strip()
    return "" if txt == "-" else txt


def _format_ts(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return str(val)[:32]


def _service_account_path() -> Path:
    raw = Path(settings.google_service_account_file)
    if raw.is_absolute():
        return raw
    backend_dir = Path(__file__).resolve().parents[2]
    for candidate in (Path.cwd() / raw, backend_dir.parent / raw, backend_dir / raw):
        if candidate.exists():
            return candidate
    return backend_dir.parent / raw


def _service_account_info() -> dict[str, Any] | None:
    """Return parsed Google Service Account dict from env/setting JSON or file if configured."""
    raw_json = (settings.google_service_account_json or os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")).strip()
    if raw_json:
        try:
            data = json.loads(raw_json)
            if isinstance(data, dict) and data.get("client_email"):
                return data
        except Exception:
            pass
    sa_path = _service_account_path()
    if sa_path.exists():
        try:
            data = json.loads(sa_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            return None
    return None


def get_sheets_transport_info() -> dict[str, Any]:
    """Describe active runtime transport for autonomous Google Sheet sync."""
    raw_sheet_id = str(workspace_setting("google_sheet_id", "") or "")
    sheet_id = extract_google_sheet_id(raw_sheet_id)
    sa_path = _service_account_path()
    sa_info = _service_account_info()
    sa_configured = bool(sa_info) or sa_path.exists()
    sa_email = str((sa_info or {}).get("client_email") or "")
    gas_url = str(workspace_setting("google_apps_script_url", "") or "").strip()

    if not sheet_id:
        transport = "unconfigured"
    elif sa_configured:
        transport = "service_account"
    elif gas_url:
        transport = "apps_script"
    else:
        transport = "needs_runtime_bridge"

    return {
        "workspace_email": current_workspace_email(),
        "google_sheet_id": sheet_id,
        "google_sheet_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid=0#gid=0" if sheet_id else "",
        "lead_tab": str(workspace_setting("google_sheet_tab", "WhatsAppLeads") or "WhatsAppLeads"),
        "messages_tab": str(workspace_setting("google_sheet_messages_tab", "WhatsAppMessages") or "WhatsAppMessages"),
        "analytics_tab": str(workspace_setting("google_sheet_analytics_tab", "AnalyticsSummary") or "AnalyticsSummary"),
        "old_tab": str(workspace_setting("google_sheet_old_tab", "OldSheetSnapshot") or "OldSheetSnapshot"),
        "verification_tab": str(workspace_setting("google_sheet_verification_tab", "VerificationHistory") or "VerificationHistory"),
        "transport": transport,
        "service_account_configured": sa_configured,
        "service_account_path": str(sa_path),
        "service_account_email": sa_email,
        "apps_script_configured": bool(gas_url),
        "auto_sync_enabled": bool(workspace_setting("google_sheet_auto_sync_enabled", True)),
        "sync_interval_seconds": max(5, min(30, int(workspace_setting("google_sheet_sync_interval_seconds", 15) or 15))),
        "dashboard_refresh_seconds": max(2, min(30, int(workspace_setting("dashboard_refresh_seconds", 2) or 2))),
        "excel_sync_enabled": bool(settings.excel_sync_enabled),
    }


def format_lead_row(lead: dict[str, Any]) -> list[str]:
    """Format a lead dictionary into canonical 19-column Google Sheet row order."""
    score = _clean_text(lead.get("score") or lead.get("Lead Score")) or "Cold"
    client_name = (
        _clean_text(lead.get("client_name") or lead.get("Client Name"))
        or _clean_text(lead.get("name"))
        or _clean_text(lead.get("sender_name"))
        or _clean_text(lead.get("phone"))
    )
    sender_name = (
        _clean_text(lead.get("sender_name") or lead.get("Sender Name"))
        or _clean_text(lead.get("name"))
        or _clean_text(lead.get("phone"))
    )
    notes_or_summary = (
        _clean_text(lead.get("notes"))
        or _clean_text(lead.get("insight_summary"))
        or _clean_text(lead.get("summary"))
        or _clean_text(lead.get("Summary / Notes"))
    )
    service_needed = (
        _clean_text(lead.get("service_needed") or lead.get("Service Needed"))
        or _clean_text(lead.get("product_interest"))
    )
    return [
        _clean_text(lead.get("id") or lead.get("Lead ID")),
        score,
        client_name,
        sender_name,
        _clean_text(lead.get("phone") or lead.get("Phone Number")),
        _clean_text(lead.get("quantity") or lead.get("order_quantity") or lead.get("Order Quantity")),
        _clean_text(lead.get("rate") or lead.get("Rate")),
        _clean_text(lead.get("quality") or lead.get("Quality")),
        _clean_text(lead.get("target_date") or lead.get("time_due") or lead.get("Time Due")),
        _clean_text(lead.get("order_size") or lead.get("Size of Order")),
        service_needed,
        _clean_text(lead.get("delivery_through") or lead.get("Delivery Through")),
        _clean_text(lead.get("stage") or lead.get("Stage")) or "Interested",
        _clean_text(lead.get("urgency") or lead.get("Urgency")) or (
            "high" if score == "Hot" else ("medium" if score == "Warm" else "low")
        ),
        _clean_text(lead.get("latest_intent") or lead.get("intent") or lead.get("Intent")),
        _clean_text(lead.get("followup_status") or lead.get("Follow-up Status")) or "pending",
        notes_or_summary,
        _clean_text(lead.get("last_message_body") or lead.get("last_message") or lead.get("Last Message"))[:500],
        _format_ts(lead.get("updated_at") or lead.get("last_interaction_at") or lead.get("Updated At")),
        _clean_text(lead.get("order_label") or lead.get("Order List"))
        or build_order_label(
            int(lead.get("order_number") or 1),
            service_needed,
            _clean_text(lead.get("quantity") or lead.get("order_quantity") or lead.get("Order Quantity")),
        ),
    ]


def lead_dict_from_db_row(lead: dict[str, Any]) -> dict[str, str]:
    vals = format_lead_row(lead)
    return {SHEET_LEAD_HEADERS[i]: vals[i] for i in range(len(SHEET_LEAD_HEADERS))}


def message_dict_from_db_row(msg: dict[str, Any]) -> dict[str, str]:
    score = _clean_text(msg.get("lead_score") or msg.get("score")) or "Cold"
    sync_label = _clean_text(msg.get("sheet_sync_status") or msg.get("sync_status")) or "Synced to DB"
    return {
        "Message ID": _clean_text(msg.get("wamid") or msg.get("id")),
        "Customer Name": (
            _clean_text(msg.get("customer_name"))
            or _clean_text(msg.get("client_name"))
            or _clean_text(msg.get("sender_name"))
            or _clean_text(msg.get("phone"))
        ),
        "Phone Number": _clean_text(msg.get("phone")),
        "Message": _clean_text(msg.get("body"))[:1000],
        "Message Type": _clean_text(msg.get("raw_type")) or "text",
        "Direction": _clean_text(msg.get("direction")) or "inbound",
        "Received At": _format_ts(msg.get("sent_at")),
        "Lead Score": score,
        "Order Quantity": _clean_text(msg.get("quantity")),
        "Rate": _clean_text(msg.get("rate")),
        "Quality": _clean_text(msg.get("quality")),
        "Time Due": _clean_text(msg.get("target_date")),
        "Size of Order": _clean_text(msg.get("order_size")),
        "Service Needed": _clean_text(msg.get("service_needed") or msg.get("product_interest")),
        "Delivery Through": _clean_text(msg.get("delivery_through")),
        "Sync Status": sync_label,
    }


def build_analytics_matrix(
    leads: list[dict[str, str]],
    messages_count: int,
    *,
    synced_at_str: str | None = None,
) -> list[list[str]]:
    """Build AnalyticsSummary rows combining live Google Sheet formulas & summary metrics."""
    ts = synced_at_str or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lead_tab = settings.google_sheet_tab or "WhatsAppLeads"
    msg_tab = settings.google_sheet_messages_tab or "WhatsAppMessages"
    q_lead = f"'{lead_tab}'" if " " in lead_tab else lead_tab
    q_msg = f"'{msg_tab}'" if " " in msg_tab else msg_tab

    rows: list[list[str]] = [
        ["Last Auto-Synced At", ts, "2-Way Sync <= 30s (WhatsApp <-> DB <-> Google Sheet <-> Website)"],
        ["Total WhatsApp Leads", f"=COUNTA({q_lead}!A2:A)", f"Live cached count: {len(leads)}"],
        ["Hot Leads (Priority Follow-up)", f'=COUNTIF({q_lead}!B2:B,"Hot")', "Urgent / Order / Payment ready"],
        ["Warm Leads (Regular Follow-up)", f'=COUNTIF({q_lead}!B2:B,"Warm")', "Pricing / Quotation / Custom inquiries"],
        ["Cold Leads (Long-Term Nurturing)", f'=COUNTIF({q_lead}!B2:B,"Cold")', "Catalog / Greeting / General chats"],
        ["Converted Leads", f'=COUNTIF({q_lead}!M2:M,"Converted")', "Orders won"],
        ["Negotiating Leads", f'=COUNTIF({q_lead}!M2:M,"Negotiating")', "Active discussions"],
        ["Pending Follow-ups", f'=COUNTIF({q_lead}!P2:P,"pending")', "Need owner follow-up"],
        ["Total Logged WhatsApp Messages", f"=COUNTA({q_msg}!A2:A)", f"Live cached count: {messages_count}"],
        ["--- Service Needed Breakdown ---", "Lead Count", "Live DB/Sheet Analysis"],
    ]
    svc_counts = Counter((r.get("Service Needed") or "Unspecified") for r in leads)
    for svc, cnt in svc_counts.most_common(12):
        rows.append([svc, str(cnt), "Service Needed"])

    rows.append(["--- Delivery Through Breakdown ---", "Lead Count", "Live DB/Sheet Analysis"])
    dlv_counts = Counter((r.get("Delivery Through") or "Not Specified") for r in leads)
    for dlv, cnt in dlv_counts.most_common(12):
        rows.append([dlv, str(cnt), "Delivery Mode"])
    return rows


def analyze_lead_dicts(
    lead_dicts: list[dict[str, str]],
    message_dicts: list[dict[str, str]],
    *,
    sync_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build structured dashboard analytics directly from Google Sheet canonical rows."""
    info = get_sheets_transport_info()
    score_counts = Counter(str(r.get("Lead Score") or "Cold") for r in lead_dicts)
    stage_counts = Counter(str(r.get("Stage") or "Interested") for r in lead_dicts)
    service_counts = Counter(str(r.get("Service Needed") or "").strip() or "Unspecified" for r in lead_dicts)
    delivery_counts = Counter(str(r.get("Delivery Through") or "").strip() or "Not Specified" for r in lead_dicts)
    quality_counts = Counter(str(r.get("Quality") or "").strip() or "Standard / Unspecified" for r in lead_dicts)

    urgent_leads = [
        {
            "Client Name": r.get("Client Name") or r.get("Sender Name") or r.get("Phone Number"),
            "Phone Number": r.get("Phone Number"),
            "Lead Score": r.get("Lead Score"),
            "Order Quantity": r.get("Order Quantity") or "-",
            "Rate": r.get("Rate") or "-",
            "Time Due": r.get("Time Due") or "-",
            "Service Needed": r.get("Service Needed") or "-",
            "Delivery Through": r.get("Delivery Through") or "-",
        }
        for r in lead_dicts
        if str(r.get("Lead Score")) == "Hot" or str(r.get("Time Due") or "").strip()
    ]

    tracked_fields = (
        "Order Quantity",
        "Rate",
        "Quality",
        "Client Name",
        "Sender Name",
        "Time Due",
        "Size of Order",
        "Service Needed",
        "Delivery Through",
    )
    coverage = {
        f: sum(1 for r in lead_dicts if str(r.get(f) or "").strip() != "")
        for f in tracked_fields
    }

    return {
        **info,
        "total_leads": len(lead_dicts),
        "total_messages": len(message_dicts),
        "hot_count": score_counts.get("Hot", 0),
        "warm_count": score_counts.get("Warm", 0),
        "cold_count": score_counts.get("Cold", 0),
        "converted_count": stage_counts.get("Converted", 0),
        "by_score": dict(score_counts),
        "by_stage": dict(stage_counts),
        "by_service": dict(service_counts.most_common(12)),
        "by_delivery": dict(delivery_counts.most_common(12)),
        "by_quality": dict(quality_counts.most_common(12)),
        "field_coverage": coverage,
        "urgent_leads": urgent_leads[:25],
        "rows": lead_dicts,
        "recent_messages": message_dicts[:100],
        "sync_state": sync_state or {},
        "last_analysis_metrics": (sync_state or {}).get("last_analysis_metrics") or {},
    }


async def record_analysis_metrics(
    conn: Any,
    *,
    analysis_ms: float,
    phone: str,
    score: str,
    service_needed: str,
    message_preview: str,
    source: str,
) -> dict[str, Any]:
    payload = {
        "analysis_ms": round(float(analysis_ms), 2),
        "analyzed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC",
        "phone": phone,
        "score": score,
        "service_needed": service_needed,
        "message_preview": (message_preview or "")[:140],
        "source": source,
    }
    await _set_setting_json(conn, scoped_setting_key("last_analysis_metrics"), payload)
    return payload


async def get_last_analysis_metrics(conn: Any) -> dict[str, Any]:
    return await _get_setting_json(conn, scoped_setting_key("last_analysis_metrics"))


async def fast_inline_ingest_message(
    conn: Any,
    *,
    phone: str,
    name: str | None,
    body: str,
    raw_type: str,
    direction: str,
    source: str,
    wamid: str,
    sent_at: Any,
) -> float:
    """Analyze & persist a real-time WhatsApp message in milliseconds for instant Website visibility."""
    from app.workers.history_import import _canonical_phone, _parse_ts, _upsert_contact

    t0 = time.perf_counter()
    canonical_phone = _canonical_phone(phone) or phone
    clean_body = (body or "").strip()
    ts_val = _parse_ts(sent_at)
    contact_id = await _upsert_contact(conn, canonical_phone, name)

    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO messages (wamid, contact_id, direction, source, raw_type, body, delivery_status, sent_at)
            VALUES (%s, %s, %s, %s, %s, %s, 'received', %s)
            ON CONFLICT (wamid) DO NOTHING
            """,
            (
                wamid,
                contact_id,
                direction,
                source,
                raw_type or "text",
                clean_body,
                ts_val,
            ),
        )

    extracted = extract_lead_order_fields(clean_body, sender_name=name or None)
    score = extracted["score"] if direction == "inbound" else "Warm"
    plan = followup_plan_for(score)
    service_needed = extracted["service_needed"]
    client_name = extracted["client_name"] or name or canonical_phone
    sender_name = extracted["sender_name"] or name or canonical_phone
    intent = (
        "custom_order"
        if (extracted["order_quantity"] or extracted["quality"])
        else ("pricing" if score == "Warm" else "greeting")
    )
    sentiment = "urgent" if score == "Hot" else ("positive" if score == "Warm" else "neutral")
    summary = f"{score} lead ({service_needed}) analyzed in real time."

    async with conn.cursor() as cur:
        await cur.execute("SELECT score FROM leads WHERE contact_id = %s ORDER BY COALESCE(order_number, 1) DESC LIMIT 1", (contact_id,))
        prev_lead = await cur.fetchone()
        await cur.execute(
            "SELECT COUNT(*) AS total_cnt, "
            "SUM(CASE WHEN direction='inbound' THEN 1 ELSE 0 END) AS in_cnt, "
            "SUM(CASE WHEN direction='outbound' THEN 1 ELSE 0 END) AS out_cnt "
            "FROM messages WHERE contact_id = %s",
            (contact_id,),
        )
        cnts = await cur.fetchone() or {}
        total_cnt = max(1, int(cnts.get("total_cnt") or 0))
        in_cnt = int(cnts.get("in_cnt") or (1 if direction == "inbound" else 0))
        out_cnt = int(cnts.get("out_cnt") or (1 if direction == "outbound" else 0))

    await upsert_contact_order_lead(
        conn,
        contact_id=contact_id,
        source="whatsapp",
        score=score,
        followup_plan=plan,
        product_interest=service_needed,
        service_needed=service_needed,
        client_name=client_name,
        sender_name=sender_name,
        quantity=extracted["order_quantity"],
        order_size=extracted["order_size"],
        rate=extracted["rate"],
        quality=extracted["quality"],
        target_date=extracted["time_due"],
        delivery_through=extracted["delivery_through"],
        latest_intent=intent,
        latest_sentiment=sentiment,
        urgency=extracted["urgency"],
        insight_summary=summary,
        message_text=clean_body,
        message_count=total_cnt,
        inbound_count=in_cnt,
        outbound_count=out_cnt,
        last_interaction_at=ts_val,
        preserve_paused_existing=True,
    )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    await record_analysis_metrics(
        conn,
        analysis_ms=elapsed_ms,
        phone=canonical_phone,
        score=score,
        service_needed=service_needed,
        message_preview=clean_body,
        source=f"webhook:{direction}",
    )
    return elapsed_ms


async def _get_setting_json(conn: Any, key: str) -> dict[str, Any]:
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT value FROM app_settings WHERE key = %s", (key,))
            row = await cur.fetchone()
        if row and isinstance(row.get("value"), dict):
            return row["value"]
        if row and isinstance(row.get("value"), str):
            return json.loads(row["value"])
    except Exception:
        pass
    return {}


async def _set_setting_json(conn: Any, key: str, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, default=str)
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (%s, %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
            """,
            (key, encoded),
        )


async def fetch_db_leads_and_messages(
    conn: Any,
    workspace_email: str | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Query DB leads and messages formatted for Google Sheet storage & dashboard analytics."""
    ws = (workspace_email or current_workspace_email()).strip().lower()
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT
                l.id, l.contact_id, c.phone, c.name, c.bot_paused_until,
                COALESCE(l.order_number, 1) AS order_number, l.order_key, l.order_label,
                l.source, l.score, l.stage,
                l.client_name, l.sender_name, l.product_interest, l.service_needed,
                l.quantity, l.order_size, l.rate, l.quality, l.target_date,
                l.delivery_through, l.latest_intent, l.latest_sentiment, l.urgency,
                l.followup_status, l.insight_summary, l.notes, l.last_interaction_at,
                l.last_synced_at, l.updated_at,
                (
                    SELECT m.body FROM messages m
                    WHERE m.contact_id = l.contact_id
                    ORDER BY m.sent_at DESC LIMIT 1
                ) AS last_message_body
            FROM leads l
            JOIN contacts c ON c.id = l.contact_id
            WHERE c.workspace_email = %s
            ORDER BY
                CASE l.score WHEN 'Hot' THEN 1 WHEN 'Warm' THEN 2 ELSE 3 END,
                COALESCE(l.last_interaction_at, l.updated_at) DESC,
                COALESCE(l.order_number, 1) DESC
            LIMIT 1000
            """,
            (ws,),
        )
        raw_leads = await cur.fetchall()

        await cur.execute(
            """
            SELECT
                m.id, m.wamid, m.body, m.raw_type, m.direction, m.sent_at,
                c.phone, c.name AS customer_name,
                l.client_name, l.sender_name, l.score AS lead_score,
                l.quantity, l.rate, l.quality, l.target_date, l.order_size,
                l.service_needed, l.product_interest, l.delivery_through,
                CASE WHEN l.last_synced_at IS NOT NULL THEN 'Synced to Google Sheet' ELSE 'Stored in DB' END AS sheet_sync_status
            FROM messages m
            JOIN contacts c ON c.id = m.contact_id
            LEFT JOIN leads l ON l.id = (
                SELECT l2.id FROM leads l2
                WHERE l2.contact_id = c.id
                ORDER BY COALESCE(l2.order_number, 1) DESC, COALESCE(l2.last_interaction_at, l2.updated_at) DESC
                LIMIT 1
            )
            WHERE c.workspace_email = %s
            ORDER BY m.sent_at DESC
            LIMIT 1000
            """,
            (ws,),
        )
        raw_msgs = await cur.fetchall()

    lead_dicts = [lead_dict_from_db_row(r) for r in raw_leads]
    msg_dicts = [message_dict_from_db_row(m) for m in raw_msgs]
    return lead_dicts, msg_dicts


def _normalize_phone_key(phone: str) -> str:
    raw = (phone or "").strip()
    if "@lid" in raw.lower():
        return raw.lower()
    digits = "".join(ch for ch in raw if ch.isdigit())
    return f"+{digits}" if len(digits) >= 7 else raw


async def apply_sheet_edits_to_db(
    conn: Any,
    sheet_rows: list[dict[str, Any]],
    baseline_by_phone: dict[str, dict[str, str]] | None = None,
    workspace_email: str | None = None,
) -> int:
    """Apply manual edits (or new rows) from Google Sheet back into SmartLead DB."""
    if not sheet_rows:
        return 0
    ws = (workspace_email or current_workspace_email()).strip().lower()
    baseline = baseline_by_phone or {}
    applied = 0

    for row in sheet_rows:
        lead_id = _clean_text(row.get("Lead ID"))
        phone = _normalize_phone_key(_clean_text(row.get("Phone Number")))
        if not lead_id and not phone:
            continue

        async with conn.cursor() as cur:
            db_lead = None
            if lead_id:
                await cur.execute(
                    """
                    SELECT l.*, c.phone, c.name AS contact_name
                    FROM leads l JOIN contacts c ON c.id = l.contact_id
                    WHERE l.id = %s AND c.workspace_email = %s
                    """,
                    (lead_id, ws),
                )
                db_lead = await cur.fetchone()
            if not db_lead and phone:
                await cur.execute(
                    """
                    SELECT l.*, c.phone, c.name AS contact_name
                    FROM leads l JOIN contacts c ON c.id = l.contact_id
                    WHERE c.phone = %s AND c.workspace_email = %s
                    ORDER BY COALESCE(l.order_number, 1) DESC
                    """,
                    (phone, ws),
                )
                phone_rows = await cur.fetchall()
                if phone_rows:
                    svc_cand = _clean_text(row.get("Service Needed"))
                    qty_cand = _clean_text(row.get("Order Quantity"))
                    action, matched, _next_num = pick_order_target(
                        phone_rows,
                        {
                            "service_needed": svc_cand,
                            "product_interest": svc_cand,
                            "order_quantity": qty_cand,
                            "quantity": qty_cand,
                            "rate": _clean_text(row.get("Rate")),
                            "quality": _clean_text(row.get("Quality")),
                            "time_due": _clean_text(row.get("Time Due")),
                        },
                        message_text=f"{svc_cand} {qty_cand}",
                    )
                    db_lead = matched if (action == "update_existing" and matched) else None

        if not db_lead and phone:
            # New lead or distinct order row manually typed into Google Sheet
            from app.workers.history_import import _upsert_contact

            name_val = _clean_text(row.get("Client Name")) or _clean_text(row.get("Sender Name")) or None
            cid = await _upsert_contact(conn, phone, name_val)
            score_val = _clean_text(row.get("Lead Score"))
            if score_val not in _VALID_SCORES:
                score_val = "Warm"
            stage_val = _clean_text(row.get("Stage"))
            if stage_val not in _VALID_STAGES:
                stage_val = "Interested"
            svc_val = _clean_text(row.get("Service Needed")) or "Google Sheet Entry"
            await upsert_contact_order_lead(
                conn,
                contact_id=cid,
                source="google_sheet",
                score=score_val,
                stage=stage_val,
                followup_plan=followup_plan_for(score_val),
                product_interest=svc_val,
                service_needed=svc_val,
                client_name=_clean_text(row.get("Client Name")) or name_val,
                sender_name=_clean_text(row.get("Sender Name")) or name_val,
                quantity=_clean_text(row.get("Order Quantity")) or None,
                order_size=_clean_text(row.get("Size of Order")) or None,
                rate=_clean_text(row.get("Rate")) or None,
                quality=_clean_text(row.get("Quality")) or None,
                target_date=_clean_text(row.get("Time Due")) or None,
                delivery_through=_clean_text(row.get("Delivery Through")) or None,
                notes=_clean_text(row.get("Summary / Notes")) or None,
                message_text=f"another order {svc_val} {_clean_text(row.get('Order Quantity'))}",
                preserve_paused_existing=False,
                mark_synced=True,
            )
            applied += 1
            continue

        if not db_lead:
            continue

        db_key = _normalize_phone_key(str(db_lead.get("phone") or "")) or str(db_lead["id"])
        prev = baseline.get(str(db_lead["id"])) or baseline.get(db_key) or {}
        updates: dict[str, Any] = {}

        for sheet_col, (db_col, kind) in _EDITABLE_SHEET_TO_DB.items():
            if sheet_col not in row:
                continue
            new_val = _clean_text(row.get(sheet_col))
            if prev:
                prev_val = _clean_text(prev.get(sheet_col))
                if new_val == prev_val:
                    continue
            else:
                # Without prior baseline (e.g. instant onEdit webhook), compare against DB value
                cur_db_val = _clean_text(db_lead.get(db_col))
                if sheet_col == "Summary / Notes":
                    cur_db_val = _clean_text(db_lead.get("notes")) or _clean_text(db_lead.get("insight_summary"))
                if new_val == cur_db_val:
                    continue

            if kind == "score":
                if new_val not in _VALID_SCORES:
                    continue
                updates["score"] = new_val
                updates["followup_plan"] = followup_plan_for(new_val)
            elif kind == "stage":
                if new_val not in _VALID_STAGES:
                    continue
                updates["stage"] = new_val
            elif kind == "followup_status":
                low_fu = new_val.lower()
                if low_fu not in _VALID_FOLLOWUPS:
                    continue
                updates["followup_status"] = low_fu
            else:
                updates[db_col] = new_val or None
                if db_col == "service_needed":
                    updates["product_interest"] = new_val or None

        if not updates:
            continue

        set_sql = ", ".join(f"{col} = %s" for col in updates.keys())
        params = list(updates.values()) + [str(db_lead["id"])]
        async with conn.cursor() as cur:
            await cur.execute(
                f"UPDATE leads SET {set_sql}, updated_at = NOW(), last_synced_at = NOW() WHERE id = %s",
                tuple(params),
            )
            if updates.get("client_name"):
                await cur.execute(
                    "UPDATE contacts SET name = %s WHERE id = %s",
                    (updates["client_name"], str(db_lead["contact_id"])),
                )
        applied += 1

    return applied


def _sa_client() -> Any:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    sa_info = _service_account_info()
    if sa_info and sa_info.get("private_key"):
        creds = service_account.Credentials.from_service_account_info(sa_info, scopes=scopes)
    else:
        sa_path = _service_account_path()
        creds = service_account.Credentials.from_service_account_file(str(sa_path), scopes=scopes)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _sa_read_leads_sync(sheet_id: str, lead_tab: str) -> list[dict[str, str]]:
    service = _sa_client()
    meta = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
    sheets_meta = meta.get("sheets", [])
    actual_tab = lead_tab
    tab_names = {s["properties"]["title"] for s in sheets_meta if s.get("properties")}
    if lead_tab not in tab_names and sheets_meta:
        actual_tab = sheets_meta[0]["properties"]["title"]
    resp = service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range=f"'{actual_tab}'!A1:T1000",
    ).execute()
    values = resp.get("values", [])
    if len(values) < 2:
        return []
    headers = [str(h).strip() for h in values[0]]
    out: list[dict[str, str]] = []
    for row in values[1:]:
        if not any(str(c).strip() for c in row):
            continue
        out.append({headers[i]: (str(row[i]) if i < len(row) else "") for i in range(len(headers)) if headers[i]})
    return out


def _sa_write_all_sync(
    sheet_id: str,
    lead_tab: str,
    messages_tab: str,
    analytics_tab: str,
    lead_matrix: list[list[str]],
    msg_matrix: list[list[str]],
    analytics_matrix: list[list[str]],
    *,
    extra_tabs: list[tuple[str, list[list[str]]]] | None = None,
) -> None:
    service = _sa_client()
    meta = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
    sheets_meta = meta.get("sheets", [])
    by_title = {s["properties"]["title"]: s["properties"]["sheetId"] for s in sheets_meta if s.get("properties")}

    tabs_to_sync: list[tuple[str, list[list[str]]]] = [
        (lead_tab, lead_matrix),
        (messages_tab, msg_matrix),
        (analytics_tab, analytics_matrix),
        *(extra_tabs or []),
    ]

    requests: list[dict[str, Any]] = []
    if lead_tab not in by_title and sheets_meta:
        first_props = sheets_meta[0]["properties"]
        requests.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": first_props["sheetId"], "title": lead_tab},
                    "fields": "title",
                }
            }
        )
        by_title[lead_tab] = first_props["sheetId"]
    for tab, _ in tabs_to_sync:
        if tab not in by_title:
            requests.append({"addSheet": {"properties": {"title": tab}}})

    if requests:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}).execute()

    for tab, _ in tabs_to_sync:
        q = f"'{tab}'" if " " in tab else tab
        service.spreadsheets().values().clear(spreadsheetId=sheet_id, range=f"{q}!A:Z", body={}).execute()

    raw_data_body = [
        {"range": f"'{tab}'!A1", "values": matrix}
        for tab, matrix in tabs_to_sync
        if tab != analytics_tab
    ]
    if raw_data_body:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=sheet_id,
            body={"valueInputOption": "RAW", "data": raw_data_body},
        ).execute()

    formula_data_body = [
        {"range": f"'{tab}'!A1", "values": matrix}
        for tab, matrix in tabs_to_sync
        if tab == analytics_tab
    ]
    if formula_data_body:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=sheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": formula_data_body},
        ).execute()


async def _apps_script_read_leads(lead_tab: str) -> list[dict[str, str]]:
    url = str(workspace_setting("google_apps_script_url", "") or "").strip()
    if not url:
        return []
    gas_secret = str(workspace_setting("google_apps_script_secret", "") or "").strip()
    params = {"action": "read_leads", "tab": lead_tab}
    if gas_secret:
        params["secret"] = gas_secret
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(str(data.get("error") or "Apps Script read failed"))
    return [r for r in (data.get("rows") or []) if isinstance(r, dict)]


async def _apps_script_push_all(
    *,
    lead_tab: str,
    messages_tab: str,
    analytics_tab: str,
    lead_rows: list[list[str]],
    msg_rows: list[list[str]],
    analytics_rows: list[list[str]],
    old_leads_tab: str | None = None,
    old_lead_rows: list[list[str]] | None = None,
    verification_tab: str | None = None,
    verification_headers: list[str] | None = None,
    verification_rows: list[list[str]] | None = None,
) -> dict[str, Any]:
    url = str(workspace_setting("google_apps_script_url", "") or "").strip()
    gas_secret = str(workspace_setting("google_apps_script_secret", "") or "").strip()
    payload: dict[str, Any] = {
        "action": "sync_all",
        "secret": gas_secret,
        "leads_tab": lead_tab,
        "messages_tab": messages_tab,
        "analytics_tab": analytics_tab,
        "lead_headers": list(SHEET_LEAD_HEADERS),
        "lead_rows": lead_rows,
        "message_headers": list(SHEET_MESSAGE_HEADERS),
        "message_rows": msg_rows,
        "analytics_headers": list(SHEET_ANALYTICS_HEADERS),
        "analytics_rows": analytics_rows,
    }
    if old_lead_rows is not None and old_leads_tab:
        payload["old_leads_tab"] = old_leads_tab
        payload["old_lead_rows"] = old_lead_rows
    if verification_rows is not None and verification_tab:
        payload["verification_tab"] = verification_tab
        payload["verification_headers"] = verification_headers or []
        payload["verification_rows"] = verification_rows
    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(str(data.get("error") or "Apps Script sync failed"))
    return data


_SEED_PHONES = frozenset(
    {
        "+919800000101",
        "+919800000102",
        "+919800000103",
        "+919800000104",
        "+919800000105",
        "+919800000106",
    }
)


async def _is_seed_only_db(conn: Any, workspace_email: str | None = None) -> bool:
    """True only when DB has untouched local preview data and zero live messages."""
    ws = (workspace_email or current_workspace_email()).strip().lower()
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT COUNT(*) AS cnt FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                WHERE c.workspace_email = %s
                  AND m.wamid IS NOT NULL
                  AND m.wamid NOT LIKE 'local_%'
                  AND m.wamid NOT LIKE 'demo_%'
                """,
                (ws,),
            )
            row = await cur.fetchone()
            return int((row or {}).get("cnt") or 0) == 0
    except Exception:
        return False


async def _hydrate_db_from_sheet_rows(conn: Any, remote_rows: list[dict[str, Any]], workspace_email: str | None = None) -> int:
    """Populate fresh Cloud/ephemeral DB from existing live Google Sheet rows instead of overwriting them."""
    ws = (workspace_email or current_workspace_email()).strip().lower()
    if not remote_rows or not await _is_seed_only_db(conn, ws):
        return 0
    non_seed = [
        r for r in remote_rows
        if (_normalize_phone_key(_clean_text(r.get("Phone Number"))) or "") not in ("", *_SEED_PHONES)
    ]
    if not non_seed:
        return 0

    from app.workers.history_import import _upsert_contact

    imported = 0
    for row in remote_rows:
        phone = _normalize_phone_key(_clean_text(row.get("Phone Number")))
        if not phone:
            continue
        sender = _clean_text(row.get("Sender Name")) or _clean_text(row.get("Client Name")) or phone
        client_name = _clean_text(row.get("Client Name")) or sender
        score = _clean_text(row.get("Lead Score"))
        if score not in ("Hot", "Warm", "Cold"):
            score = "Cold"
        stage = _clean_text(row.get("Stage"))
        if stage not in ("Interested", "Negotiating", "Converted", "Lost"):
            stage = "Interested"
        fu_status = _clean_text(row.get("Follow-up Status")).lower()
        if fu_status not in ("pending", "scheduled", "completed", "overdue"):
            fu_status = "pending"
        service = _clean_text(row.get("Service Needed"))
        qty = _clean_text(row.get("Order Quantity"))
        rate = _clean_text(row.get("Rate"))
        quality = _clean_text(row.get("Quality"))
        due = _clean_text(row.get("Time Due"))
        size = _clean_text(row.get("Size of Order"))
        delivery = _clean_text(row.get("Delivery Through"))
        notes = _clean_text(row.get("Summary / Notes"))
        last_msg = _clean_text(row.get("Last Message"))

        order_list_txt = _clean_text(row.get("Order List"))
        order_num_match = re.search(r"Order\s*#\s*(\d+)", order_list_txt, flags=re.IGNORECASE)
        explicit_order_num = int(order_num_match.group(1)) if order_num_match else None

        contact_id = await _upsert_contact(conn, phone, sender or client_name)
        res = await upsert_contact_order_lead(
            conn,
            contact_id=contact_id,
            source="google_sheet",
            score=score,
            stage=stage,
            followup_plan=followup_plan_for(score),
            product_interest=service,
            service_needed=service,
            client_name=client_name,
            sender_name=sender,
            quantity=qty,
            order_size=size,
            rate=rate,
            quality=quality,
            target_date=due,
            delivery_through=delivery,
            notes=notes or None,
            message_text=last_msg,
            explicit_order_number=explicit_order_num,
            mark_synced=True,
        )
        if res.get("lead_id"):
            if fu_status and fu_status != "pending":
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE leads SET followup_status = %s WHERE id = %s",
                        (fu_status, str(res["lead_id"])),
                    )
            if last_msg:
                msg_sig = f"{phone}|{explicit_order_num or 1}|{last_msg}".encode("utf-8")
                msg_wamid = f"sheet_hydrate_{hashlib.sha1(msg_sig).hexdigest()[:16]}"
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO messages (wamid, contact_id, direction, source, raw_type, body, delivery_status)
                        VALUES (%s, %s, 'inbound', 'live', 'text', %s, 'received')
                        ON CONFLICT (wamid) DO NOTHING
                        """,
                        (msg_wamid, contact_id, last_msg),
                    )
            imported += 1

    if imported:
        remote_phones = {_normalize_phone_key(_clean_text(r.get("Phone Number"))) for r in remote_rows}
        stale_seed_phones = sorted(_SEED_PHONES - remote_phones)
        if stale_seed_phones:
            async with conn.cursor() as cur:
                for sp in stale_seed_phones:
                    await cur.execute("DELETE FROM contacts WHERE phone = %s AND workspace_email = %s", (sp, ws))
    return imported


def create_new_google_spreadsheet_sync(
    title: str,
    *,
    lead_tab: str = "WhatsAppLeads",
    messages_tab: str = "WhatsAppMessages",
    analytics_tab: str = "AnalyticsSummary",
    old_tab: str = "OldSheetSnapshot",
    verification_tab: str = "VerificationHistory",
    owner_wa_number: str = "",
    owner_email: str = "",
) -> dict[str, Any]:
    """Create a brand-new Google Spreadsheet via configured Service Account & seed headers."""
    sa_info = _service_account_info()
    if not sa_info:
        raise RuntimeError(
            "Google Service Account JSON is not configured; paste a new Google Sheet URL or download the starter workbook instead."
        )
    service = _sa_client()
    tab_titles = [lead_tab, messages_tab, analytics_tab, old_tab, verification_tab]
    created = (
        service.spreadsheets()
        .create(
            body={
                "properties": {"title": title},
                "sheets": [{"properties": {"title": t}} for t in tab_titles],
            }
        )
        .execute()
    )
    sheet_id = str(created.get("spreadsheetId") or "").strip()
    if not sheet_id:
        raise RuntimeError("Google Sheets API did not return a spreadsheetId.")
    _sa_write_all_sync(
        sheet_id,
        lead_tab,
        messages_tab,
        analytics_tab,
        [list(SHEET_LEAD_HEADERS)],
        [list(SHEET_MESSAGE_HEADERS)],
        [list(SHEET_ANALYTICS_HEADERS)] + build_analytics_matrix([], 0, synced_at_str="Initialized"),
        extra_tabs=[
            (old_tab, [list(SHEET_LEAD_HEADERS)]),
            (
                verification_tab,
                [
                    [
                        "Verification Date (IST)",
                        "Old Snapshot Date",
                        "New Snapshot Date",
                        "Old Leads",
                        "New Leads",
                        "Added Leads",
                        "Changed Leads",
                        "Old Messages",
                        "New Messages",
                        "Added Messages",
                        "Old SHA-256",
                        "New SHA-256",
                        "Status",
                        "Verified At",
                    ]
                ],
            ),
        ],
    )
    return {
        "created_remote": True,
        "google_sheet_id": sheet_id,
        "google_sheet_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid=0#gid=0",
        "owner_wa_number": owner_wa_number,
        "owner_email": owner_email,
    }


def build_starter_workbook_bytes(
    *,
    user_email: str,
    wa_business_number: str = "",
    lead_tab: str = "WhatsAppLeads",
    messages_tab: str = "WhatsAppMessages",
    analytics_tab: str = "AnalyticsSummary",
    old_tab: str = "OldSheetSnapshot",
    verification_tab: str = "VerificationHistory",
) -> bytes:
    """Build a per-user 5-tab starter `.xlsx` workbook ready to import into a new Google Sheet."""
    import io
    from openpyxl import Workbook

    wb = Workbook()
    ws_leads = wb.active
    ws_leads.title = lead_tab[:31]
    ws_leads.append(list(SHEET_LEAD_HEADERS))

    ws_msgs = wb.create_sheet(messages_tab[:31])
    ws_msgs.append(list(SHEET_MESSAGE_HEADERS))

    ws_ana = wb.create_sheet(analytics_tab[:31])
    ws_ana.append(list(SHEET_ANALYTICS_HEADERS))
    for row in build_analytics_matrix([], 0, synced_at_str=f"Workspace {user_email} ({wa_business_number or 'Pending WA'})"):
        ws_ana.append(row)

    ws_old = wb.create_sheet(old_tab[:31])
    ws_old.append(list(SHEET_LEAD_HEADERS))

    ws_ver = wb.create_sheet(verification_tab[:31])
    ws_ver.append(
        [
            "Verification Date (IST)",
            "Old Snapshot Date",
            "New Snapshot Date",
            "Old Leads",
            "New Leads",
            "Added Leads",
            "Changed Leads",
            "Old Messages",
            "New Messages",
            "Added Messages",
            "Old SHA-256",
            "New SHA-256",
            "Status",
            "Verified At",
        ]
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def sync_google_sheet_bidirectional(
    conn: Any,
    *,
    force_push: bool = False,
    pull_edits: bool = True,
) -> dict[str, Any]:
    """Perform 2-way sync between SmartLead DB and Google Sheet (`WhatsAppLeads` + `WhatsAppMessages` + `AnalyticsSummary`)."""
    async with _SHEET_SYNC_LOCK:
        ws = current_workspace_email()
        info = get_sheets_transport_info()
        sheet_id = info["google_sheet_id"]
        transport = info["transport"]
        lead_tab = info["lead_tab"]
        messages_tab = info["messages_tab"]
        analytics_tab = info["analytics_tab"]
        sync_key = scoped_setting_key("google_sheet_sync_state", ws)
        snap_key = scoped_setting_key("google_sheet_last_snapshot", ws)
        ver_key = scoped_setting_key("daily_sheet_verification", ws)
        prev_state = await _get_setting_json(conn, sync_key)
        baseline_map = await _get_setting_json(conn, snap_key)

        edits_applied = 0
        pull_error = ""

        # Step 1: Pull manual edits from Google Sheet -> DB (hydrating fresh Cloud DB first if needed)
        if (pull_edits or await _is_seed_only_db(conn, ws)) and sheet_id and transport in ("service_account", "apps_script"):
            try:
                if transport == "service_account":
                    remote_rows = await asyncio.to_thread(_sa_read_leads_sync, sheet_id, lead_tab)
                else:
                    remote_rows = await _apps_script_read_leads(lead_tab)
                if remote_rows:
                    hydrated = await _hydrate_db_from_sheet_rows(conn, remote_rows, ws)
                    edits_applied = hydrated + (
                        await apply_sheet_edits_to_db(conn, remote_rows, baseline_map, workspace_email=ws)
                        if pull_edits and not hydrated
                        else 0
                    )
            except Exception as exc:
                pull_error = str(exc)[:400]
                logger.warning("Google Sheet pull step skipped: %s", pull_error)

        # Step 2: Query canonical DB state & hash for push deduplication
        lead_dicts, msg_dicts = await fetch_db_leads_and_messages(conn, workspace_email=ws)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        lead_rows = [[r.get(h, "") for h in SHEET_LEAD_HEADERS] for r in lead_dicts]
        msg_rows = [[m.get(h, "") for h in SHEET_MESSAGE_HEADERS] for m in msg_dicts[:500]]
        lead_matrix = [list(SHEET_LEAD_HEADERS)] + lead_rows
        msg_matrix = [list(SHEET_MESSAGE_HEADERS)] + msg_rows
        analytics_rows = build_analytics_matrix(lead_dicts, len(msg_dicts), synced_at_str=now_iso)
        analytics_matrix = [list(SHEET_ANALYTICS_HEADERS)] + analytics_rows

        extra_tabs: list[tuple[str, list[list[str]]]] = []
        old_lead_rows_payload: list[list[str]] | None = None
        verification_rows_payload: list[list[str]] | None = None
        verification_headers_list: list[str] | None = None
        old_tab = info.get("old_tab") or "OldSheetSnapshot"
        ver_tab = info.get("verification_tab") or "VerificationHistory"
        ver_state = await _get_setting_json(conn, ver_key)
        if ver_state.get("old_snapshot") or ver_state.get("history"):
            from app.services.sheet_verification import (
                SHEET_VERIFICATION_HEADERS,
                get_verification_rows_for_sheet,
            )

            old_lead_rows_payload, verification_rows_payload = get_verification_rows_for_sheet(ver_state)
            verification_headers_list = list(SHEET_VERIFICATION_HEADERS)
            extra_tabs = [
                (old_tab, [list(SHEET_LEAD_HEADERS)] + old_lead_rows_payload),
                (ver_tab, [verification_headers_list] + verification_rows_payload),
            ]

        # Hash excluding volatile Updated At if nothing changed
        stable_fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "leads": [r[:-1] for r in lead_rows],
                    "msgs": [[c for c in m[:-1]] for m in msg_rows[:200]],
                    "ver_at": str(ver_state.get("last_rollover_at") or ""),
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        already_clean = (
            not force_push
            and edits_applied == 0
            and prev_state.get("payload_hash") == stable_fingerprint
            and prev_state.get("status") == "synced"
        )

        sync_status = "cached" if already_clean else "pending"
        push_error = pull_error

        if not sheet_id:
            sync_status = "unconfigured"
            push_error = "GOOGLE_SHEET_ID is not set."
        elif transport == "needs_runtime_bridge":
            sync_status = "needs_runtime_bridge"
            push_error = (
                "Google Sheet is accessible via signed-in gsheets CLI in Antigravity, "
                "or configure Service Account JSON / Google Apps Script Web App URL for 24/7 background auto-sync."
            )
        elif not already_clean:
            try:
                if transport == "service_account":
                    sa_kwargs: dict[str, Any] = {}
                    if extra_tabs and "extra_tabs" in inspect.signature(_sa_write_all_sync).parameters:
                        sa_kwargs["extra_tabs"] = extra_tabs
                    await asyncio.to_thread(
                        _sa_write_all_sync,
                        sheet_id,
                        lead_tab,
                        messages_tab,
                        analytics_tab,
                        lead_matrix,
                        msg_matrix,
                        analytics_matrix,
                        **sa_kwargs,
                    )
                elif transport == "apps_script":
                    push_kwargs: dict[str, Any] = {
                        "lead_tab": lead_tab,
                        "messages_tab": messages_tab,
                        "analytics_tab": analytics_tab,
                        "lead_rows": lead_rows,
                        "msg_rows": msg_rows,
                        "analytics_rows": analytics_rows,
                    }
                    sig_params = inspect.signature(_apps_script_push_all).parameters
                    accepts_extra = (
                        any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
                        or "old_leads_tab" in sig_params
                    )
                    if accepts_extra and old_lead_rows_payload is not None and verification_rows_payload is not None:
                        push_kwargs.update(
                            {
                                "old_leads_tab": old_tab,
                                "old_lead_rows": old_lead_rows_payload,
                                "verification_tab": ver_tab,
                                "verification_headers": verification_headers_list or [],
                                "verification_rows": verification_rows_payload,
                            }
                        )
                    await _apps_script_push_all(**push_kwargs)
                sync_status = "synced"
                push_error = pull_error
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        UPDATE leads SET last_synced_at = NOW()
                        WHERE contact_id IN (SELECT id FROM contacts WHERE workspace_email = %s)
                        """,
                        (ws,),
                    )
            except Exception as exc:
                sync_status = "error"
                push_error = str(exc)[:500]
                logger.warning("Google Sheet push failed (%s): %s", transport, push_error)

        new_baseline = {
            (r.get("Lead ID") or _normalize_phone_key(r.get("Phone Number", ""))): {
                col: r.get(col, "") for col in _EDITABLE_SHEET_TO_DB
            }
            for r in lead_dicts
            if r.get("Phone Number") or r.get("Lead ID")
        }
        new_state = {
            "workspace_email": ws,
            "status": sync_status,
            "transport": transport,
            "google_sheet_id": sheet_id,
            "google_sheet_url": info["google_sheet_url"],
            "lead_tab": lead_tab,
            "messages_tab": messages_tab,
            "analytics_tab": analytics_tab,
            "rows_synced": len(lead_dicts),
            "messages_synced": len(msg_rows),
            "sheet_edits_applied": edits_applied,
            "last_synced_at": now_iso if sync_status in ("synced", "cached") else prev_state.get("last_synced_at"),
            "last_attempt_at": now_iso,
            "payload_hash": stable_fingerprint if sync_status in ("synced", "cached") else prev_state.get("payload_hash"),
            "last_error": push_error or None,
        }
        await _set_setting_json(conn, snap_key, new_baseline)
        await _set_setting_json(conn, sync_key, new_state)
        await conn.commit()

        analysis = analyze_lead_dicts(lead_dicts, msg_dicts, sync_state=new_state)
        return {**new_state, "analysis": analysis}


def sync_leads_to_sheet_sync(leads: list[dict[str, Any]]) -> int:
    """Synchronous legacy helper: writes formatted leads via configured Service Account."""
    sheet_id = extract_google_sheet_id(settings.google_sheet_id)
    if not sheet_id:
        logger.info("GOOGLE_SHEET_ID not configured; skipping direct Sheets sync.")
        return 0
    sa_path = _service_account_path()
    if not sa_path.exists():
        logger.warning("Service account file not found at %s; skipping Sheets sync.", sa_path)
        return 0

    lead_dicts = [lead_dict_from_db_row(l) for l in leads]
    lead_matrix = [list(SHEET_LEAD_HEADERS)] + [[d[h] for h in SHEET_LEAD_HEADERS] for d in lead_dicts]
    analytics_matrix = [list(SHEET_ANALYTICS_HEADERS)] + build_analytics_matrix(lead_dicts, 0)
    _sa_write_all_sync(
        sheet_id,
        settings.google_sheet_tab or "WhatsAppLeads",
        settings.google_sheet_messages_tab or "WhatsAppMessages",
        settings.google_sheet_analytics_tab or "AnalyticsSummary",
        lead_matrix,
        [list(SHEET_MESSAGE_HEADERS)],
        analytics_matrix,
    )
    return len(leads)


async def sync_leads_to_sheet(leads: list[dict[str, Any]]) -> int:
    return await asyncio.to_thread(sync_leads_to_sheet_sync, leads)


async def notify_n8n(webhook_path: str, payload: dict[str, Any]) -> bool:
    """Fire-and-forget safe alert/notification to self-hosted n8n webhook."""
    if not settings.n8n_base_url:
        logger.debug("N8N_BASE_URL not configured; skipping webhook %s", webhook_path)
        return False
    url = f"{settings.n8n_base_url.rstrip('/')}/{webhook_path.lstrip('/')}"
    headers = {"Content-Type": "application/json"}
    if settings.n8n_webhook_secret:
        headers["X-N8N-Secret"] = settings.n8n_webhook_secret
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                logger.warning("n8n webhook %s returned HTTP %s", webhook_path, resp.status_code)
                return False
            return True
    except Exception as exc:
        logger.warning("Failed to notify n8n (%s): %s", webhook_path, type(exc).__name__)
        return False
