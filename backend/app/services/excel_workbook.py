"""Local Excel (.xlsx) workbook store & analyzer for WhatsApp leads and messages."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.config import settings

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WORKBOOK_LOCK = threading.Lock()

EXCEL_LEAD_HEADERS: tuple[str, ...] = (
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
    "Summary / Notes",
    "Last Message",
    "Updated At",
)

EXCEL_MESSAGE_LOG_HEADERS: tuple[str, ...] = (
    "Message ID",
    "Client Name",
    "Sender Name",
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
)

_SCORE_FILLS = {
    "Hot": PatternFill(start_color="FFE4E6", end_color="FFE4E6", fill_type="solid"),
    "Warm": PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
    "Cold": PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid"),
}
_HEADER_FILL = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_SUMMARY_TITLE_FONT = Font(name="Calibri", size=13, bold=True, color="0F172A")


def resolve_local_excel_path(path_override: str | Path | None = None) -> Path:
    raw = str(path_override or settings.excel_local_file_path or "data/WA-SmartLead-Leads.xlsx").strip()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = _REPO_ROOT / candidate
    candidate.parent.mkdir(parents=True, exist_ok=True)
    return candidate


def _norm_phone_key(phone: str | None) -> str:
    txt = str(phone or "").strip()
    digits = "".join(ch for ch in txt if ch.isdigit())
    if len(digits) >= 7:
        return f"+{digits}"
    return txt


def _style_sheet_table(ws: Any, headers: tuple[str, ...], rows: list[list[Any]], *, score_col_idx: int | None = None) -> None:
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(rows) + 1)}"

    for col_i, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_i, value=h)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center")

    for row_i, row_vals in enumerate(rows, start=2):
        score_val = str(row_vals[score_col_idx] or "") if score_col_idx is not None and score_col_idx < len(row_vals) else ""
        row_fill = _SCORE_FILLS.get(score_val)
        for col_i, val in enumerate(row_vals, start=1):
            c = ws.cell(row=row_i, column=col_i, value="" if val is None else val)
            if row_fill is not None:
                c.fill = row_fill
            c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)

    for col_i, h in enumerate(headers, start=1):
        max_len = len(h)
        for row_vals in rows[:200]:
            v = str(row_vals[col_i - 1] or "")
            if len(v) > max_len:
                max_len = len(v)
        ws.column_dimensions[get_column_letter(col_i)].width = min(max(max_len + 4, 14), 48)


def _load_or_init_sheets(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not path.exists():
        return [], []
    wb = load_workbook(path, data_only=True)
    lead_rows: list[dict[str, Any]] = []
    if "WhatsAppLeads" in wb.sheetnames:
        ws = wb["WhatsAppLeads"]
        headers = [str(cell.value or "").strip() for cell in next(ws.iter_rows(min_row=1, max_row=1), [])]
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not any(row):
                continue
            item = {headers[i]: (row[i] if i < len(row) else "") for i in range(len(headers)) if headers[i]}
            if item.get("Phone Number") or item.get("Sender Name") or item.get("Client Name"):
                lead_rows.append(item)

    msg_rows: list[dict[str, Any]] = []
    if "WhatsAppMessages" in wb.sheetnames:
        ws_m = wb["WhatsAppMessages"]
        m_headers = [str(cell.value or "").strip() for cell in next(ws_m.iter_rows(min_row=1, max_row=1), [])]
        for row in ws_m.iter_rows(min_row=2, values_only=True):
            if not any(row):
                continue
            item = {m_headers[i]: (row[i] if i < len(row) else "") for i in range(len(m_headers)) if m_headers[i]}
            if item.get("Message ID") or item.get("Message"):
                msg_rows.append(item)
    wb.close()
    return lead_rows, msg_rows


def _build_and_save_workbook(path: Path, lead_dicts: list[dict[str, Any]], msg_dicts: list[dict[str, Any]]) -> None:
    wb = Workbook()
    ws_leads = wb.active
    ws_leads.title = "WhatsAppLeads"

    rank_order = {"Hot": 0, "Warm": 1, "Cold": 2}
    sorted_leads = sorted(
        lead_dicts,
        key=lambda r: str(r.get("Updated At") or ""),
        reverse=True,
    )
    sorted_leads.sort(
        key=lambda r: rank_order.get(str(r.get("Lead Score") or "Cold"), 3),
    )

    lead_matrix = [[r.get(h, "") for h in EXCEL_LEAD_HEADERS] for r in sorted_leads]
    _style_sheet_table(ws_leads, EXCEL_LEAD_HEADERS, lead_matrix, score_col_idx=0)

    ws_msgs = wb.create_sheet("WhatsAppMessages")
    msg_matrix = [[r.get(h, "") for h in EXCEL_MESSAGE_LOG_HEADERS] for r in msg_dicts]
    _style_sheet_table(ws_msgs, EXCEL_MESSAGE_LOG_HEADERS, msg_matrix, score_col_idx=8)

    ws_sum = wb.create_sheet("LeadAnalysisSummary")
    ws_sum["A1"] = "WA-SmartLead Excel Lead & Order Analysis"
    ws_sum["A1"].font = _SUMMARY_TITLE_FONT
    ws_sum["A3"] = "Metric"
    ws_sum["B3"] = "Value"
    ws_sum["A3"].fill = _HEADER_FILL
    ws_sum["B3"].fill = _HEADER_FILL
    ws_sum["A3"].font = _HEADER_FONT
    ws_sum["B3"].font = _HEADER_FONT

    hot_cnt = sum(1 for r in sorted_leads if r.get("Lead Score") == "Hot")
    warm_cnt = sum(1 for r in sorted_leads if r.get("Lead Score") == "Warm")
    cold_cnt = sum(1 for r in sorted_leads if r.get("Lead Score") == "Cold")

    metrics = [
        ("Total Leads in Excel", f'=COUNTA(WhatsAppLeads!D2:D{max(2, len(sorted_leads) + 1)})'),
        ("Hot Leads", '=COUNTIF(WhatsAppLeads!A2:A5000,"Hot")'),
        ("Warm Leads", '=COUNTIF(WhatsAppLeads!A2:A5000,"Warm")'),
        ("Cold Leads", '=COUNTIF(WhatsAppLeads!A2:A5000,"Cold")'),
        ("Total WhatsApp Messages Logged", f'=COUNTA(WhatsAppMessages!A2:A{max(2, len(msg_dicts) + 1)})'),
        ("Leads With Order Quantity", sum(1 for r in sorted_leads if str(r.get("Order Quantity") or "").strip())),
        ("Leads With Rate / Budget", sum(1 for r in sorted_leads if str(r.get("Rate") or "").strip())),
        ("Leads With Delivery Through", sum(1 for r in sorted_leads if str(r.get("Delivery Through") or "").strip())),
        ("Snapshot Counts (Hot / Warm / Cold)", f"{hot_cnt} / {warm_cnt} / {cold_cnt}"),
    ]
    for idx, (label, val) in enumerate(metrics, start=4):
        ws_sum.cell(row=idx, column=1, value=label)
        ws_sum.cell(row=idx, column=2, value=val)

    svc_counter = Counter(str(r.get("Service Needed") or "").strip() for r in sorted_leads if str(r.get("Service Needed") or "").strip())
    del_counter = Counter(str(r.get("Delivery Through") or "").strip() for r in sorted_leads if str(r.get("Delivery Through") or "").strip())

    ws_sum["D3"] = "Service Needed"
    ws_sum["E3"] = "Leads"
    ws_sum["D3"].fill = _HEADER_FILL
    ws_sum["E3"].fill = _HEADER_FILL
    ws_sum["D3"].font = _HEADER_FONT
    ws_sum["E3"].font = _HEADER_FONT
    for idx, (svc, cnt) in enumerate(svc_counter.most_common(15), start=4):
        ws_sum.cell(row=idx, column=4, value=svc)
        ws_sum.cell(row=idx, column=5, value=cnt)

    ws_sum["G3"] = "Delivery Through"
    ws_sum["H3"] = "Leads"
    ws_sum["G3"].fill = _HEADER_FILL
    ws_sum["H3"].fill = _HEADER_FILL
    ws_sum["G3"].font = _HEADER_FONT
    ws_sum["H3"].font = _HEADER_FONT
    for idx, (dlv, cnt) in enumerate(del_counter.most_common(15), start=4):
        ws_sum.cell(row=idx, column=7, value=dlv)
        ws_sum.cell(row=idx, column=8, value=cnt)

    for col_letter, width in (("A", 34), ("B", 22), ("D", 34), ("E", 10), ("G", 30), ("H", 10)):
        ws_sum.column_dimensions[col_letter].width = width

    with tempfile.NamedTemporaryFile(dir=str(path.parent), suffix=".tmp.xlsx", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        wb.save(tmp_path)
        wb.close()
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _merge_non_empty(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    for k, v in incoming.items():
        if v is not None and str(v).strip() != "":
            merged[k] = v
        elif k not in merged:
            merged[k] = ""
    return merged


def upsert_lead_entry_to_excel(
    *,
    lead_row: dict[str, Any],
    message_row: dict[str, Any] | None = None,
    path_override: str | Path | None = None,
) -> dict[str, Any]:
    """Upsert a lead row into `WhatsAppLeads` and optionally append a message row to `WhatsAppMessages`."""
    path = resolve_local_excel_path(path_override)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    phone_key = _norm_phone_key(lead_row.get("phone") or lead_row.get("Phone Number"))
    score = str(lead_row.get("score") or lead_row.get("Lead Score") or "Cold")
    if score not in ("Hot", "Warm", "Cold"):
        score = "Warm"

    normalized_lead = {
        "Lead Score": score,
        "Client Name": str(lead_row.get("client_name") or lead_row.get("Client Name") or lead_row.get("name") or lead_row.get("sender_name") or phone_key or ""),
        "Sender Name": str(lead_row.get("sender_name") or lead_row.get("Sender Name") or lead_row.get("name") or phone_key or ""),
        "Phone Number": phone_key,
        "Order Quantity": str(lead_row.get("order_quantity") or lead_row.get("quantity") or lead_row.get("Order Quantity") or ""),
        "Rate": str(lead_row.get("rate") or lead_row.get("Rate") or ""),
        "Quality": str(lead_row.get("quality") or lead_row.get("Quality") or ""),
        "Time Due": str(lead_row.get("time_due") or lead_row.get("target_date") or lead_row.get("Time Due") or ""),
        "Size of Order": str(lead_row.get("order_size") or lead_row.get("Size of Order") or ""),
        "Service Needed": str(lead_row.get("service_needed") or lead_row.get("Service Needed") or lead_row.get("product_interest") or ""),
        "Delivery Through": str(lead_row.get("delivery_through") or lead_row.get("Delivery Through") or ""),
        "Stage": str(lead_row.get("stage") or lead_row.get("Stage") or "Interested"),
        "Urgency": str(lead_row.get("urgency") or lead_row.get("Urgency") or ("high" if score == "Hot" else ("medium" if score == "Warm" else "low"))),
        "Intent": str(lead_row.get("intent") or lead_row.get("latest_intent") or lead_row.get("Intent") or ""),
        "Summary / Notes": str(lead_row.get("notes") or lead_row.get("insight_summary") or lead_row.get("summary") or lead_row.get("Summary / Notes") or ""),
        "Last Message": str(lead_row.get("last_message") or lead_row.get("message") or lead_row.get("Last Message") or ""),
        "Updated At": str(lead_row.get("updated_at") or lead_row.get("Updated At") or now_iso),
    }

    with _WORKBOOK_LOCK:
        existing_leads, existing_msgs = _load_or_init_sheets(path)
        lead_index = -1
        for i, item in enumerate(existing_leads):
            if _norm_phone_key(item.get("Phone Number")) == phone_key and phone_key:
                lead_index = i
                break

        if lead_index >= 0:
            existing_leads[lead_index] = _merge_non_empty(existing_leads[lead_index], normalized_lead)
            row_num = lead_index + 2
        else:
            existing_leads.append(normalized_lead)
            row_num = len(existing_leads) + 1

        if message_row and str(message_row.get("message") or message_row.get("body") or message_row.get("Message") or "").strip():
            msg_id = str(message_row.get("message_id") or message_row.get("wamid") or message_row.get("id") or message_row.get("Message ID") or f"msg_{len(existing_msgs) + 1}")
            if not any(str(m.get("Message ID") or "") == msg_id for m in existing_msgs):
                existing_msgs.append(
                    {
                        "Message ID": msg_id,
                        "Client Name": normalized_lead["Client Name"],
                        "Sender Name": normalized_lead["Sender Name"],
                        "Phone Number": phone_key,
                        "Message": str(message_row.get("message") or message_row.get("body") or message_row.get("Message") or ""),
                        "Message Type": str(message_row.get("message_type") or message_row.get("raw_type") or "text"),
                        "Direction": str(message_row.get("direction") or "inbound"),
                        "Received At": str(message_row.get("received_at") or message_row.get("sent_at") or now_iso),
                        "Lead Score": normalized_lead["Lead Score"],
                        "Order Quantity": normalized_lead["Order Quantity"],
                        "Rate": normalized_lead["Rate"],
                        "Quality": normalized_lead["Quality"],
                        "Time Due": normalized_lead["Time Due"],
                        "Size of Order": normalized_lead["Size of Order"],
                        "Service Needed": normalized_lead["Service Needed"],
                        "Delivery Through": normalized_lead["Delivery Through"],
                    }
                )

        _build_and_save_workbook(path, existing_leads, existing_msgs)

    return {
        "file_path": str(path),
        "row_number": row_num,
        "total_leads": len(existing_leads),
        "total_messages": len(existing_msgs),
        "lead": normalized_lead,
    }


def rebuild_workbook_from_db_rows(
    lead_rows: list[dict[str, Any]],
    message_rows: list[dict[str, Any]],
    *,
    path_override: str | Path | None = None,
) -> dict[str, Any]:
    """Rebuild/merge DB leads and messages into the Excel workbook cleanly."""
    path = resolve_local_excel_path(path_override)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with _WORKBOOK_LOCK:
        existing_leads, existing_msgs = _load_or_init_sheets(path)
        by_phone: dict[str, dict[str, Any]] = {}
        for item in existing_leads:
            pk = _norm_phone_key(item.get("Phone Number"))
            if pk:
                by_phone[pk] = item

        for r in lead_rows:
            pk = _norm_phone_key(r.get("phone"))
            if not pk:
                continue
            inc = {
                "Lead Score": str(r.get("score") or "Cold"),
                "Client Name": str(r.get("client_name") or r.get("name") or r.get("sender_name") or pk),
                "Sender Name": str(r.get("sender_name") or r.get("name") or pk),
                "Phone Number": pk,
                "Order Quantity": str(r.get("quantity") or ""),
                "Rate": str(r.get("rate") or ""),
                "Quality": str(r.get("quality") or ""),
                "Time Due": str(r.get("target_date") or ""),
                "Size of Order": str(r.get("order_size") or ""),
                "Service Needed": str(r.get("service_needed") or r.get("product_interest") or ""),
                "Delivery Through": str(r.get("delivery_through") or ""),
                "Stage": str(r.get("stage") or "Interested"),
                "Urgency": str(r.get("urgency") or "low"),
                "Intent": str(r.get("latest_intent") or ""),
                "Summary / Notes": str(r.get("notes") or r.get("insight_summary") or ""),
                "Last Message": str(r.get("last_message_body") or ""),
                "Updated At": str(r.get("last_interaction_at") or r.get("updated_at") or now_iso),
            }
            by_phone[pk] = _merge_non_empty(by_phone.get(pk, {}), inc)

        seen_msg_ids = {str(m.get("Message ID") or "") for m in existing_msgs if m.get("Message ID")}
        for m in message_rows:
            mid = str(m.get("wamid") or m.get("id") or "")
            if not mid or mid in seen_msg_ids:
                continue
            seen_msg_ids.add(mid)
            pk = _norm_phone_key(m.get("phone"))
            lead_ctx = by_phone.get(pk, {})
            existing_msgs.append(
                {
                    "Message ID": mid,
                    "Client Name": str(m.get("client_name") or m.get("customer_name") or lead_ctx.get("Client Name") or pk),
                    "Sender Name": str(m.get("sender_name") or m.get("customer_name") or lead_ctx.get("Sender Name") or pk),
                    "Phone Number": pk,
                    "Message": str(m.get("body") or ""),
                    "Message Type": str(m.get("raw_type") or "text"),
                    "Direction": str(m.get("direction") or "inbound"),
                    "Received At": str(m.get("sent_at") or now_iso),
                    "Lead Score": str(m.get("lead_score") or lead_ctx.get("Lead Score") or "Cold"),
                    "Order Quantity": str(m.get("quantity") or lead_ctx.get("Order Quantity") or ""),
                    "Rate": str(m.get("rate") or lead_ctx.get("Rate") or ""),
                    "Quality": str(m.get("quality") or lead_ctx.get("Quality") or ""),
                    "Time Due": str(m.get("target_date") or lead_ctx.get("Time Due") or ""),
                    "Size of Order": str(m.get("order_size") or lead_ctx.get("Size of Order") or ""),
                    "Service Needed": str(m.get("service_needed") or lead_ctx.get("Service Needed") or ""),
                    "Delivery Through": str(m.get("delivery_through") or lead_ctx.get("Delivery Through") or ""),
                }
            )

        merged_leads = list(by_phone.values())
        _build_and_save_workbook(path, merged_leads, existing_msgs)

    return {
        "file_path": str(path),
        "total_leads": len(merged_leads),
        "total_messages": len(existing_msgs),
    }


def analyze_excel_workbook(path_override: str | Path | None = None) -> dict[str, Any]:
    """Read `WhatsAppLeads` and `WhatsAppMessages` directly from Excel and return structured analytics."""
    path = resolve_local_excel_path(path_override)
    with _WORKBOOK_LOCK:
        leads, msgs = _load_or_init_sheets(path)

    score_counts = Counter(str(r.get("Lead Score") or "Cold") for r in leads)
    stage_counts = Counter(str(r.get("Stage") or "Interested") for r in leads)
    service_counts = Counter(
        str(r.get("Service Needed") or "").strip() or "Unspecified"
        for r in leads
    )
    delivery_counts = Counter(
        str(r.get("Delivery Through") or "").strip() or "Not Specified"
        for r in leads
    )
    quality_counts = Counter(
        str(r.get("Quality") or "").strip() or "Standard / Unspecified"
        for r in leads
    )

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
        for r in leads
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
        f: sum(1 for r in leads if str(r.get(f) or "").strip() != "")
        for f in tracked_fields
    }

    return {
        "file_path": str(path),
        "file_exists": path.exists(),
        "total_leads": len(leads),
        "total_messages": len(msgs),
        "hot_count": score_counts.get("Hot", 0),
        "warm_count": score_counts.get("Warm", 0),
        "cold_count": score_counts.get("Cold", 0),
        "by_score": dict(score_counts),
        "by_stage": dict(stage_counts),
        "by_service": dict(service_counts.most_common(12)),
        "by_delivery": dict(delivery_counts.most_common(12)),
        "by_quality": dict(quality_counts.most_common(12)),
        "field_coverage": coverage,
        "urgent_leads": urgent_leads[:25],
        "rows": leads,
        "recent_messages": msgs[-50:][::-1],
    }
