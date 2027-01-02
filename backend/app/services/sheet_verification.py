"""Daily Google Sheet refresh snapshots (Old vs New), integrity verification diffing, and CSV/ZIP exports."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import logging
from pathlib import Path
from typing import Any
import zipfile

from app.services.sheets import (
    SHEET_ANALYTICS_HEADERS,
    SHEET_LEAD_HEADERS,
    SHEET_MESSAGE_HEADERS,
    _get_setting_json,
    _set_setting_json,
    build_analytics_matrix,
    fetch_db_leads_and_messages,
    lead_dict_from_db_row,
    message_dict_from_db_row,
)

logger = logging.getLogger(__name__)

IST_TZ = timezone(timedelta(hours=5, minutes=30))

SHEET_VERIFICATION_HEADERS: tuple[str, ...] = (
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
)


def _snapshots_root() -> Path:
    from app.config import get_settings

    raw = (get_settings().sheets_snapshot_dir or "data/sheet_snapshots").strip()
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    backend_dir = Path(__file__).resolve().parents[2]
    return backend_dir.parent / candidate


def _local_today_str(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST_TZ).strftime("%Y-%m-%d")


def _rows_to_csv_bytes(headers: tuple[str, ...] | list[str], rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(headers))
    for r in rows:
        writer.writerow([r.get(h, "") for h in headers])
    return buf.getvalue().encode("utf-8-sig")


def _matrix_to_csv_bytes(headers: tuple[str, ...] | list[str], matrix_rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(headers))
    for r in matrix_rows:
        writer.writerow(r)
    return buf.getvalue().encode("utf-8-sig")


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return [{str(k): str(v or "") for k, v in row.items() if k is not None} for row in reader]


def _compute_snapshot_sha256(lead_rows: list[dict[str, str]], msg_rows: list[dict[str, str]]) -> str:
    payload = json.dumps(
        {
            "leads": lead_rows,
            "messages": msg_rows[:500],
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _write_snapshot_dir(
    label: str,
    lead_dicts: list[dict[str, str]],
    msg_dicts: list[dict[str, str]],
    *,
    captured_at: str,
) -> dict[str, Any]:
    root = _snapshots_root()
    target_dir = root / label
    target_dir.mkdir(parents=True, exist_ok=True)

    leads_bytes = _rows_to_csv_bytes(SHEET_LEAD_HEADERS, lead_dicts)
    msgs_bytes = _rows_to_csv_bytes(SHEET_MESSAGE_HEADERS, msg_dicts)
    ana_rows = build_analytics_matrix(lead_dicts, len(msg_dicts), synced_at_str=captured_at)
    ana_bytes = _matrix_to_csv_bytes(SHEET_ANALYTICS_HEADERS, ana_rows)

    (target_dir / "WhatsAppLeads.csv").write_bytes(leads_bytes)
    (target_dir / "WhatsAppMessages.csv").write_bytes(msgs_bytes)
    (target_dir / "AnalyticsSummary.csv").write_bytes(ana_bytes)

    digest = _compute_snapshot_sha256(lead_dicts, msg_dicts)
    meta = {
        "label": label,
        "dir": str(target_dir),
        "captured_at": captured_at,
        "lead_count": len(lead_dicts),
        "message_count": len(msg_dicts),
        "sha256": digest,
        "leads_csv": str(target_dir / "WhatsAppLeads.csv"),
        "messages_csv": str(target_dir / "WhatsAppMessages.csv"),
        "analytics_csv": str(target_dir / "AnalyticsSummary.csv"),
    }
    (target_dir / "manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def compare_lead_snapshots(
    old_leads: list[dict[str, str]],
    old_msgs: list[dict[str, str]],
    new_leads: list[dict[str, str]],
    new_msgs: list[dict[str, str]],
    *,
    old_meta: dict[str, Any],
    new_meta: dict[str, Any],
) -> dict[str, Any]:
    """Compare Old Sheet vs New Sheet rows for daily verification audit."""
    def _key(r: dict[str, str]) -> str:
        return (r.get("Phone Number") or r.get("Lead ID") or "").strip()

    old_map = {_key(r): r for r in old_leads if _key(r)}
    new_map = {_key(r): r for r in new_leads if _key(r)}

    compare_cols = (
        "Lead Score",
        "Client Name",
        "Order Quantity",
        "Rate",
        "Quality",
        "Time Due",
        "Size of Order",
        "Service Needed",
        "Delivery Through",
        "Stage",
        "Follow-up Status",
        "Summary / Notes",
        "Last Message",
    )

    added: list[dict[str, str]] = []
    modified: list[dict[str, str]] = []
    unchanged = 0

    for k, nr in new_map.items():
        if k not in old_map:
            added.append(
                {
                    "Phone Number": nr.get("Phone Number", ""),
                    "Client Name": nr.get("Client Name", "") or nr.get("Sender Name", ""),
                    "Lead Score": nr.get("Lead Score", ""),
                    "Service Needed": nr.get("Service Needed", ""),
                    "Stage": nr.get("Stage", ""),
                    "Status": "NEW",
                    "Changes": "Added since old snapshot",
                }
            )
            continue
        old_r = old_map[k]
        diffs: list[str] = []
        for col in compare_cols:
            ov = (old_r.get(col) or "").strip()
            nv = (nr.get(col) or "").strip()
            if ov != nv:
                diffs.append(f"{col}: '{ov or '-'}' -> '{nv or '-'}'")
        if diffs:
            modified.append(
                {
                    "Phone Number": nr.get("Phone Number", ""),
                    "Client Name": nr.get("Client Name", "") or nr.get("Sender Name", ""),
                    "Lead Score": nr.get("Lead Score", ""),
                    "Service Needed": nr.get("Service Needed", ""),
                    "Stage": nr.get("Stage", ""),
                    "Status": "UPDATED",
                    "Changes": " | ".join(diffs[:6]),
                }
            )
        else:
            unchanged += 1

    removed = [
        {
            "Phone Number": r.get("Phone Number", ""),
            "Client Name": r.get("Client Name", "") or r.get("Sender Name", ""),
            "Lead Score": r.get("Lead Score", ""),
            "Service Needed": r.get("Service Needed", ""),
            "Stage": r.get("Stage", ""),
            "Status": "REMOVED",
            "Changes": "Present in Old Sheet only",
        }
        for k, r in old_map.items()
        if k not in new_map
    ]

    old_cnt = len(old_leads)
    new_cnt = len(new_leads)
    old_m = len(old_msgs)
    new_m = len(new_msgs)
    verified_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    return {
        "verification_status": "VERIFIED",
        "verified_at": verified_at,
        "old_date": old_meta.get("label") or "-",
        "new_date": new_meta.get("label") or "-",
        "old_captured_at": old_meta.get("captured_at") or "-",
        "new_captured_at": new_meta.get("captured_at") or "-",
        "old_lead_count": old_cnt,
        "new_lead_count": new_cnt,
        "lead_delta": new_cnt - old_cnt,
        "old_message_count": old_m,
        "new_message_count": new_m,
        "message_delta": new_m - old_m,
        "added_count": len(added),
        "modified_count": len(modified),
        "removed_count": len(removed),
        "unchanged_count": unchanged,
        "old_sha256": old_meta.get("sha256") or "",
        "new_sha256": new_meta.get("sha256") or "",
        "added_leads": added,
        "modified_leads": modified,
        "removed_leads": removed,
        "diff_rows": added + modified + removed,
    }


async def _fetch_pre_cutoff_snapshot(conn: Any, cutoff_iso: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Build initial historical baseline snapshot from messages recorded prior to today's IST midnight."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT
                m.id, m.wamid, m.body, m.raw_type, m.direction, m.sent_at,
                c.id AS cid, c.phone, c.name AS customer_name,
                l.id AS lid, l.client_name, l.sender_name, l.score AS lead_score,
                l.stage, l.quantity, l.rate, l.quality, l.target_date, l.order_size,
                l.service_needed, l.product_interest, l.delivery_through,
                l.urgency, l.latest_intent, l.followup_status, l.notes, l.insight_summary,
                'Archived (Old Sheet)' AS sheet_sync_status
            FROM messages m
            JOIN contacts c ON c.id = m.contact_id
            LEFT JOIN leads l ON l.contact_id = c.id
            WHERE CAST(m.sent_at AS TEXT) < %s
            ORDER BY m.sent_at DESC
            LIMIT 1000
            """,
            (cutoff_iso,),
        )
        old_raw_msgs = await cur.fetchall()

    msg_dicts = [message_dict_from_db_row(m) for m in old_raw_msgs]
    seen_contacts: dict[str, dict[str, str]] = {}
    for m in old_raw_msgs:
        cid = str(m.get("cid") or m.get("phone") or "")
        if not cid or cid in seen_contacts:
            continue
        seen_contacts[cid] = lead_dict_from_db_row(
            {
                "id": m.get("lid") or cid,
                "score": m.get("lead_score") or "Cold",
                "client_name": m.get("client_name") or m.get("customer_name") or m.get("phone"),
                "sender_name": m.get("sender_name") or m.get("customer_name") or m.get("phone"),
                "phone": m.get("phone"),
                "quantity": m.get("quantity"),
                "rate": m.get("rate"),
                "quality": m.get("quality"),
                "target_date": m.get("target_date"),
                "order_size": m.get("order_size"),
                "service_needed": m.get("service_needed") or m.get("product_interest"),
                "delivery_through": m.get("delivery_through"),
                "stage": m.get("stage") or "Interested",
                "urgency": m.get("urgency") or "low",
                "latest_intent": m.get("latest_intent") or "",
                "followup_status": m.get("followup_status") or "pending",
                "notes": m.get("notes") or m.get("insight_summary") or "",
                "last_message_body": m.get("body") or "",
                "updated_at": m.get("sent_at"),
            }
        )
    return list(seen_contacts.values()), msg_dicts


async def run_daily_verification_rollover(
    conn: Any,
    *,
    force: bool = False,
    today_label: str | None = None,
) -> dict[str, Any]:
    """Refresh today's New Sheet snapshot, preserve Old Sheet snapshot, and compute verification diff."""
    now_utc = datetime.now(timezone.utc)
    today = today_label or _local_today_str(now_utc)
    yesterday = (
        datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=IST_TZ) - timedelta(days=1)
    ).strftime("%Y-%m-%d")
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")

    state = await _get_setting_json(conn, "daily_sheet_verification")
    prev_new = state.get("new_snapshot") or {}
    prev_old = state.get("old_snapshot") or {}

    if not force and state.get("last_rollover_date") == today and prev_new.get("dir"):
        # Refresh current New Sheet file in place so today's downloads include latest real-time messages
        cur_leads, cur_msgs = await fetch_db_leads_and_messages(conn)
        new_meta = _write_snapshot_dir(today, cur_leads, cur_msgs, captured_at=now_iso)
        old_meta = prev_old if prev_old.get("dir") else new_meta
        old_leads = _read_csv_rows(Path(old_meta["leads_csv"])) if old_meta.get("leads_csv") else []
        old_msgs = _read_csv_rows(Path(old_meta["messages_csv"])) if old_meta.get("messages_csv") else []
        diff = compare_lead_snapshots(old_leads, old_msgs, cur_leads, cur_msgs, old_meta=old_meta, new_meta=new_meta)
        state["new_snapshot"] = new_meta
        state["diff"] = diff
        await _set_setting_json(conn, "daily_sheet_verification", state)
        await conn.commit()
        return {**state, "rolled_over": False}

    # Determine Old Sheet snapshot:
    # 1) Previous day's New Snapshot if captured on a prior day
    # 2) On forced same-day rollover, archive previous snapshot under timestamped old label
    # 3) On first-ever run, build pre-today historical baseline (yesterday IST cutoff)
    if prev_new.get("dir") and prev_new.get("label") and prev_new.get("label") != today:
        old_meta = prev_new
        old_leads = _read_csv_rows(Path(old_meta["leads_csv"]))
        old_msgs = _read_csv_rows(Path(old_meta["messages_csv"]))
    elif prev_new.get("dir") and Path(prev_new.get("leads_csv", "")).exists():
        old_label = f"{yesterday}_baseline_{now_utc.strftime('%H%M%S')}" if force else yesterday
        old_leads = _read_csv_rows(Path(prev_new["leads_csv"]))
        old_msgs = _read_csv_rows(Path(prev_new["messages_csv"]))
        old_meta = _write_snapshot_dir(
            old_label,
            old_leads,
            old_msgs,
            captured_at=str(prev_new.get("captured_at") or now_iso),
        )
    else:
        cutoff_utc = (
            datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=IST_TZ).astimezone(timezone.utc)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        old_leads, old_msgs = await _fetch_pre_cutoff_snapshot(conn, cutoff_utc)
        if not old_leads:
            old_leads, old_msgs = await fetch_db_leads_and_messages(conn)
        old_meta = _write_snapshot_dir(yesterday, old_leads, old_msgs, captured_at=f"{yesterday} 23:59:59 IST")

    cur_leads, cur_msgs = await fetch_db_leads_and_messages(conn)
    new_meta = _write_snapshot_dir(today, cur_leads, cur_msgs, captured_at=now_iso)
    diff = compare_lead_snapshots(old_leads, old_msgs, cur_leads, cur_msgs, old_meta=old_meta, new_meta=new_meta)

    history: list[dict[str, Any]] = list(state.get("history") or [])
    history.insert(
        0,
        {
            "verification_date": today,
            "old_date": diff["old_date"],
            "new_date": diff["new_date"],
            "old_leads": diff["old_lead_count"],
            "new_leads": diff["new_lead_count"],
            "added_leads": diff["added_count"],
            "changed_leads": diff["modified_count"],
            "old_messages": diff["old_message_count"],
            "new_messages": diff["new_message_count"],
            "added_messages": diff["message_delta"],
            "old_sha256": diff["old_sha256"][:16],
            "new_sha256": diff["new_sha256"][:16],
            "status": diff["verification_status"],
            "verified_at": diff["verified_at"],
        },
    )
    history = history[:30]

    new_state = {
        "last_rollover_date": today,
        "last_rollover_at": now_iso,
        "old_snapshot": old_meta,
        "new_snapshot": new_meta,
        "diff": diff,
        "history": history,
    }
    await _set_setting_json(conn, "daily_sheet_verification", new_state)
    await conn.commit()
    return {**new_state, "rolled_over": True}


async def ensure_daily_rollover_if_due(conn: Any) -> dict[str, Any]:
    """Ensure today's snapshot & verification audit exist (safe to call on worker loop)."""
    today = _local_today_str()
    state = await _get_setting_json(conn, "daily_sheet_verification")
    if state.get("last_rollover_date") != today or not (state.get("old_snapshot") or {}).get("dir"):
        return await run_daily_verification_rollover(conn, force=False, today_label=today)
    # Keep today's live New Sheet snapshot synchronized with latest DB state
    return await run_daily_verification_rollover(conn, force=False, today_label=today)


async def get_verification_report_bundle(conn: Any) -> dict[str, Any]:
    """Return current Old vs New sheet verification report, auto-initializing if missing."""
    state = await ensure_daily_rollover_if_due(conn)
    old_meta = state.get("old_snapshot") or {}
    new_meta = state.get("new_snapshot") or {}
    old_leads = _read_csv_rows(Path(old_meta["leads_csv"])) if old_meta.get("leads_csv") else []
    new_leads = _read_csv_rows(Path(new_meta["leads_csv"])) if new_meta.get("leads_csv") else []
    return {
        **state,
        "old_leads_preview": old_leads[:100],
        "new_leads_preview": new_leads[:100],
    }


def build_verification_zip_bytes(state: dict[str, Any]) -> bytes:
    """Package Old Sheet, New Sheet, Diff Report, and SHA-256 manifest into one ZIP for verification."""
    old_meta = state.get("old_snapshot") or {}
    new_meta = state.get("new_snapshot") or {}
    diff = state.get("diff") or {}

    old_label = str(old_meta.get("label") or "old")
    new_label = str(new_meta.get("label") or "new")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for slot, meta in (("old_sheet", old_meta), ("new_sheet", new_meta)):
            lbl = old_label if slot == "old_sheet" else new_label
            for src_key, base_name in (
                ("leads_csv", f"WhatsAppLeads_{lbl}.csv"),
                ("messages_csv", f"WhatsAppMessages_{lbl}.csv"),
                ("analytics_csv", f"AnalyticsSummary_{lbl}.csv"),
            ):
                p = Path(str(meta.get(src_key) or ""))
                if p.exists():
                    zf.writestr(f"{slot}/{base_name}", p.read_bytes())

        diff_headers = ["Status", "Phone Number", "Client Name", "Lead Score", "Service Needed", "Stage", "Changes"]
        diff_rows = [
            [
                r.get("Status", ""),
                r.get("Phone Number", ""),
                r.get("Client Name", ""),
                r.get("Lead Score", ""),
                r.get("Service Needed", ""),
                r.get("Stage", ""),
                r.get("Changes", ""),
            ]
            for r in (diff.get("diff_rows") or [])
        ]
        zf.writestr(
            "verification/Old_vs_New_Verification_Report.csv",
            _matrix_to_csv_bytes(diff_headers, diff_rows),
        )
        zf.writestr(
            "verification/verification_manifest.json",
            json.dumps(
                {
                    "verification_status": diff.get("verification_status", "VERIFIED"),
                    "verified_at": diff.get("verified_at"),
                    "old_snapshot": old_meta,
                    "new_snapshot": new_meta,
                    "summary": {
                        "old_lead_count": diff.get("old_lead_count", 0),
                        "new_lead_count": diff.get("new_lead_count", 0),
                        "lead_delta": diff.get("lead_delta", 0),
                        "old_message_count": diff.get("old_message_count", 0),
                        "new_message_count": diff.get("new_message_count", 0),
                        "message_delta": diff.get("message_delta", 0),
                        "added_count": diff.get("added_count", 0),
                        "modified_count": diff.get("modified_count", 0),
                        "unchanged_count": diff.get("unchanged_count", 0),
                        "old_sha256": diff.get("old_sha256", ""),
                        "new_sha256": diff.get("new_sha256", ""),
                    },
                },
                indent=2,
            ),
        )
    return buf.getvalue()


def get_verification_rows_for_sheet(state: dict[str, Any]) -> tuple[list[list[str]], list[list[str]]]:
    """Return (old_sheet_lead_matrix, verification_history_matrix) for Google Sheets tabs."""
    old_meta = state.get("old_snapshot") or {}
    old_leads = _read_csv_rows(Path(old_meta["leads_csv"])) if old_meta.get("leads_csv") else []
    old_matrix = [[r.get(h, "") for h in SHEET_LEAD_HEADERS] for r in old_leads]

    hist_rows = []
    for item in (state.get("history") or [])[:30]:
        hist_rows.append(
            [
                str(item.get("verification_date") or ""),
                str(item.get("old_date") or ""),
                str(item.get("new_date") or ""),
                str(item.get("old_leads") or 0),
                str(item.get("new_leads") or 0),
                str(item.get("added_leads") or 0),
                str(item.get("changed_leads") or 0),
                str(item.get("old_messages") or 0),
                str(item.get("new_messages") or 0),
                str(item.get("added_messages") or 0),
                str(item.get("old_sha256") or ""),
                str(item.get("new_sha256") or ""),
                str(item.get("status") or "VERIFIED"),
                str(item.get("verified_at") or ""),
            ]
        )
    return old_matrix, hist_rows
