"""Unified Google Sheets primary storage, two-way <=30s auto-sync, Apps Script bridge, and n8n ingest APIs."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
import hmac
import logging
import os
from pathlib import Path
import time
from typing import Any, Literal
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from app.auth import authenticate_owner_token, require_owner, security
from app.config import settings
from app.db import pool
from app.services.env_sync import persist_env_updates
from app.services.lead_extractor import extract_lead_order_fields
from app.services.scoring import followup_plan_for
from app.services.sheet_verification import (
    SHEET_VERIFICATION_HEADERS,
    build_single_snapshot_xlsx_bytes,
    build_verification_comparison_xlsx_bytes,
    build_verification_zip_bytes,
    ensure_daily_rollover_if_due,
    get_verification_report_bundle,
    get_verification_rows_for_sheet,
    run_daily_verification_rollover,
)
from app.services.sheets import (
    SHEET_ANALYTICS_HEADERS,
    SHEET_LEAD_HEADERS,
    SHEET_MESSAGE_HEADERS,
    _get_setting_json,
    _set_setting_json,
    analyze_lead_dicts,
    apply_sheet_edits_to_db,
    build_analytics_matrix,
    extract_google_sheet_id,
    fetch_db_leads_and_messages,
    get_last_analysis_metrics,
    get_sheets_transport_info,
    record_analysis_metrics,
    sync_google_sheet_bidirectional,
)
from app.services.workspaces import (
    bind_workspace,
    current_workspace_email,
    resolve_workspace_for_webhook,
    scoped_setting_key,
    upsert_workspace,
    workspace_setting,
)
from app.workers.history_import import _canonical_phone, _upsert_contact

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/sheets", tags=["google-sheets"])


class SheetsConfigureRequest(BaseModel):
    google_sheet_id: str = Field(..., min_length=6, max_length=500)
    google_sheet_tab: str = Field("WhatsAppLeads", max_length=120)
    google_sheet_messages_tab: str = Field("WhatsAppMessages", max_length=120)
    google_sheet_analytics_tab: str = Field("AnalyticsSummary", max_length=120)
    google_apps_script_url: str = Field("", max_length=500)
    google_apps_script_secret: str = Field("", max_length=200)
    google_sheet_auto_sync_enabled: bool = True
    google_sheet_sync_interval_seconds: int = Field(15, ge=5, le=30)
    dashboard_refresh_seconds: int = Field(2, ge=2, le=30)
    excel_sync_enabled: bool = False


class N8NSheetIngestRequest(BaseModel):
    phone: str = Field(..., min_length=4, max_length=64)
    client_name: str = Field("", max_length=120)
    sender_name: str = Field("", max_length=120)
    name: str = Field("", max_length=120)
    score: str = Field("", max_length=16)
    stage: str = Field("Interested", max_length=32)
    urgency: str = Field("", max_length=16)
    intent: str = Field("", max_length=64)
    sentiment: str = Field("neutral", max_length=32)
    order_quantity: str = Field("", max_length=80)
    quantity: str = Field("", max_length=80)
    rate: str = Field("", max_length=120)
    quality: str = Field("", max_length=120)
    time_due: str = Field("", max_length=120)
    target_date: str = Field("", max_length=120)
    order_size: str = Field("", max_length=120)
    service_needed: str = Field("", max_length=200)
    product_interest: str = Field("", max_length=200)
    delivery_through: str = Field("", max_length=120)
    summary: str = Field("", max_length=500)
    notes: str = Field("", max_length=1000)
    message: str = Field("", max_length=4000)
    message_id: str = Field("", max_length=200)
    message_type: str = Field("text", max_length=32)
    direction: str = Field("inbound", max_length=16)
    received_at: str = Field("", max_length=64)
    keywords: list[str] = Field(default_factory=list)
    workspace_email: str = Field("", max_length=254)
    business_number: str = Field("", max_length=32)


class AppsScriptEditWebhookRequest(BaseModel):
    secret: str = Field("", max_length=200)
    row: dict[str, Any] = Field(default_factory=dict)
    workspace_email: str = Field("", max_length=254)
    google_sheet_id: str = Field("", max_length=500)


def _verify_owner_or_n8n(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    x_n8n_secret: str | None = Header(default=None),
) -> None:
    if credentials is not None:
        authenticate_owner_token(credentials.credentials)
        return
    if settings.n8n_webhook_secret:
        if x_n8n_secret and hmac.compare_digest(x_n8n_secret.strip(), settings.n8n_webhook_secret):
            return
        raise HTTPException(status_code=401, detail="Invalid or missing X-N8N-Secret")
    if settings.local_demo_mode:
        return
    raise HTTPException(status_code=401, detail="Authentication required")


@router.get("/status", dependencies=[Depends(require_owner)])
async def get_google_sheets_status() -> dict[str, Any]:
    info = get_sheets_transport_info()
    state: dict[str, Any] = {}
    last_metrics: dict[str, Any] = {}
    if pool.is_open:
        async with pool.connection() as conn:
            state = await _get_setting_json(conn, scoped_setting_key("google_sheet_sync_state"))
            last_metrics = await get_last_analysis_metrics(conn)
    return {
        **info,
        "last_sync_state": state,
        "last_analysis_metrics": last_metrics,
    }


def _verify_feed_access(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    x_n8n_secret: str | None = Header(default=None),
    secret: str | None = Query(default=None),
) -> None:
    if credentials is not None:
        authenticate_owner_token(credentials.credentials)
        return
    accepted = [
        val.strip()
        for val in (settings.google_apps_script_secret, settings.n8n_webhook_secret)
        if val and val.strip()
    ]
    supplied = (x_n8n_secret or secret or "").strip()
    if accepted:
        if any(hmac.compare_digest(supplied, cand) for cand in accepted):
            return
        raise HTTPException(status_code=401, detail="Invalid or missing feed secret")
    if settings.local_demo_mode:
        return
    raise HTTPException(status_code=401, detail="Authentication required")


@router.get("/feed", dependencies=[Depends(_verify_feed_access)])
async def get_google_sheet_live_feed(
    workspace: str = Query(default=""),
    sheet_id: str = Query(default=""),
) -> dict[str, Any]:
    """Fast real-time feed consumed by Google Sheet Apps Script (every 30s) and n8n."""
    if not pool.is_open:
        info = get_sheets_transport_info()
        return {
            "status": "ok",
            "leads_tab": info["lead_tab"],
            "messages_tab": info["messages_tab"],
            "analytics_tab": info["analytics_tab"],
            "old_leads_tab": info["old_tab"],
            "verification_tab": info["verification_tab"],
            "lead_headers": list(SHEET_LEAD_HEADERS),
            "lead_rows": [],
            "message_headers": list(SHEET_MESSAGE_HEADERS),
            "message_rows": [],
            "analytics_headers": list(SHEET_ANALYTICS_HEADERS),
            "analytics_rows": [],
            "old_lead_rows": [],
            "verification_headers": list(SHEET_VERIFICATION_HEADERS),
            "verification_rows": [],
            "last_analysis_metrics": {},
        }
    async with pool.connection() as conn:
        ws_ctx: Any = nullcontext()
        if workspace.strip() or sheet_id.strip():
            ws_row = await resolve_workspace_for_webhook(
                conn, workspace_email=workspace.strip(), sheet_id=sheet_id.strip()
            )
            if ws_row and ws_row.get("email"):
                ws_ctx = bind_workspace(ws_row["email"], ws_row)
        with ws_ctx:
            info = get_sheets_transport_info()
            ver_state = await ensure_daily_rollover_if_due(conn)
            lead_dicts, msg_dicts = await fetch_db_leads_and_messages(conn)
            last_metrics = await get_last_analysis_metrics(conn)
    old_lead_rows, verification_rows = get_verification_rows_for_sheet(ver_state)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lead_rows = [[r.get(h, "") for h in SHEET_LEAD_HEADERS] for r in lead_dicts]
    msg_rows = [[m.get(h, "") for h in SHEET_MESSAGE_HEADERS] for m in msg_dicts[:500]]
    ana_rows = build_analytics_matrix(lead_dicts, len(msg_dicts), synced_at_str=now_iso)
    return {
        "status": "ok",
        "generated_at": now_iso,
        "leads_tab": info["lead_tab"],
        "messages_tab": info["messages_tab"],
        "analytics_tab": info["analytics_tab"],
        "old_leads_tab": info["old_tab"],
        "verification_tab": info["verification_tab"],
        "lead_headers": list(SHEET_LEAD_HEADERS),
        "lead_rows": lead_rows,
        "message_headers": list(SHEET_MESSAGE_HEADERS),
        "message_rows": msg_rows,
        "analytics_headers": list(SHEET_ANALYTICS_HEADERS),
        "analytics_rows": ana_rows,
        "old_lead_rows": old_lead_rows,
        "verification_headers": list(SHEET_VERIFICATION_HEADERS),
        "verification_rows": verification_rows,
        "daily_verification": {
            "last_rollover_date": ver_state.get("last_rollover_date"),
            "last_rollover_at": ver_state.get("last_rollover_at"),
            "diff_summary": {k: v for k, v in (ver_state.get("diff") or {}).items() if k != "diff_rows"},
        },
        "last_analysis_metrics": last_metrics,
    }


@router.post("/configure", dependencies=[Depends(require_owner)])
async def configure_google_sheets(payload: SheetsConfigureRequest) -> dict[str, Any]:
    sheet_id = extract_google_sheet_id(payload.google_sheet_id)
    if not sheet_id:
        raise HTTPException(status_code=400, detail="Valid Google Sheet URL or ID is required.")

    ws_email = current_workspace_email()
    written: list[str] = []
    if pool.is_open:
        async with pool.connection() as conn:
            saved_ws = await upsert_workspace(
                conn,
                email=ws_email,
                google_sheet_id=sheet_id,
                google_sheet_tab=(payload.google_sheet_tab or "WhatsAppLeads").strip(),
                google_sheet_messages_tab=(payload.google_sheet_messages_tab or "WhatsAppMessages").strip(),
                google_sheet_analytics_tab=(payload.google_sheet_analytics_tab or "AnalyticsSummary").strip(),
                google_apps_script_url=payload.google_apps_script_url.strip() or None,
                google_apps_script_secret=payload.google_apps_script_secret.strip() or None,
                google_sheet_auto_sync_enabled=payload.google_sheet_auto_sync_enabled,
                google_sheet_sync_interval_seconds=payload.google_sheet_sync_interval_seconds,
                dashboard_refresh_seconds=payload.dashboard_refresh_seconds,
            )
            from app.services.workspaces import _WS_ROW_CTX

            _WS_ROW_CTX.set(saved_ws)
    else:
        updates: dict[str, str] = {
            "GOOGLE_SHEET_ID": sheet_id,
            "GOOGLE_SHEET_TAB": (payload.google_sheet_tab or "WhatsAppLeads").strip(),
            "GOOGLE_SHEET_MESSAGES_TAB": (payload.google_sheet_messages_tab or "WhatsAppMessages").strip(),
            "GOOGLE_SHEET_ANALYTICS_TAB": (payload.google_sheet_analytics_tab or "AnalyticsSummary").strip(),
            "GOOGLE_SHEET_AUTO_SYNC_ENABLED": "true" if payload.google_sheet_auto_sync_enabled else "false",
            "GOOGLE_SHEET_SYNC_INTERVAL_SECONDS": str(payload.google_sheet_sync_interval_seconds),
            "DASHBOARD_REFRESH_SECONDS": str(payload.dashboard_refresh_seconds),
            "EXCEL_SYNC_ENABLED": "true" if payload.excel_sync_enabled else "false",
        }
        if payload.google_apps_script_url.strip():
            updates["GOOGLE_APPS_SCRIPT_URL"] = payload.google_apps_script_url.strip()
        if payload.google_apps_script_secret.strip():
            updates["GOOGLE_APPS_SCRIPT_SECRET"] = payload.google_apps_script_secret.strip()
        written = persist_env_updates(updates)

    return {
        "status": "updated",
        "updated_files": written,
        **get_sheets_transport_info(),
    }


@router.get("/leads-analysis", dependencies=[Depends(require_owner)])
async def get_google_sheets_leads_analysis(refresh: bool = Query(default=False)) -> dict[str, Any]:
    """Return live lead & order breakdown synced with the Google Sheet schema."""
    if not pool.is_open:
        return analyze_lead_dicts([], [])
    async with pool.connection() as conn:
        if refresh:
            res = await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=True)
            out = res["analysis"]
            out["last_analysis_metrics"] = await get_last_analysis_metrics(conn)
            return out
        lead_dicts, msg_dicts = await fetch_db_leads_and_messages(conn)
        state = await _get_setting_json(conn, scoped_setting_key("google_sheet_sync_state"))
        last_metrics = await get_last_analysis_metrics(conn)
    state["last_analysis_metrics"] = last_metrics
    return analyze_lead_dicts(lead_dicts, msg_dicts, sync_state=state)


@router.get("/export-csv", dependencies=[Depends(require_owner)])
async def export_google_sheet_leads_csv() -> PlainTextResponse:
    """Download CSV matching the live WhatsAppLeads Google Sheet columns."""
    import csv
    import io
    from app.services.sheets import SHEET_LEAD_HEADERS

    rows: list[dict[str, str]] = []
    if pool.is_open:
        async with pool.connection() as conn:
            rows, _ = await fetch_db_leads_and_messages(conn)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(SHEET_LEAD_HEADERS)
    for r in rows:
        writer.writerow([r.get(h, "") for h in SHEET_LEAD_HEADERS])

    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="WA-SmartLead-GoogleSheet-Leads.csv"'},
    )


@router.post("/sync-now", dependencies=[Depends(require_owner)])
async def sync_google_sheets_now() -> dict[str, Any]:
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")
    async with pool.connection() as conn:
        return await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=True)


@router.post("/sync-bidirectional", dependencies=[Depends(_verify_owner_or_n8n)])
async def sync_google_sheets_bidirectional_webhook(
    include_openwa_catchup: bool = Query(default=False),
) -> dict[str, Any]:
    """Scheduled n8n / Website / Google Sheet 30s unified two-way sync endpoint."""
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")

    catchup_res: dict[str, Any] = {}
    if include_openwa_catchup and settings.openwa_api_key.strip():
        try:
            from app.services.openwa_sync import sync_openwa_recent_messages

            async with pool.connection() as conn:
                catchup_res = await sync_openwa_recent_messages(
                    conn,
                    chat_limit=8,
                    messages_per_chat=10,
                    analyze=True,
                    only_changed=True,
                    live_recent_cutoff_hours=24,
                )
        except Exception as exc:
            logger.debug("OpenWA catch-up during 30s sheet sync skipped: %s", type(exc).__name__)

    async with pool.connection() as conn:
        res = await sync_google_sheet_bidirectional(conn, force_push=False, pull_edits=True)
    return {**res, "openwa_catchup": catchup_res}


@router.post("/n8n-ingest", dependencies=[Depends(_verify_owner_or_n8n)])
async def ingest_analyzed_lead_for_google_sheets(payload: N8NSheetIngestRequest) -> dict[str, Any]:
    """Unified n8n webhook endpoint: extract 9 order fields, persist to DB, and push to Google Sheet."""
    t0 = time.perf_counter()
    canonical_phone = _canonical_phone(payload.phone)
    if not canonical_phone:
        raise HTTPException(status_code=400, detail="Valid phone or chat JID is required.")

    raw_sender = (payload.sender_name or payload.name or "").strip()
    sender_name = "" if (raw_sender == canonical_phone or raw_sender.endswith("@lid")) else raw_sender

    extracted = extract_lead_order_fields(
        payload.message,
        sender_name=sender_name or None,
        explicit_client_name=payload.client_name.strip() or None,
    )

    score = payload.score.strip() if payload.score.strip() in ("Hot", "Warm", "Cold") else extracted["score"]
    urgency = payload.urgency.strip().lower() if payload.urgency.strip().lower() in ("high", "medium", "low") else extracted["urgency"]
    client_name = payload.client_name.strip() or extracted["client_name"] or sender_name or canonical_phone
    final_sender = sender_name or extracted["sender_name"] or client_name
    quantity = (payload.order_quantity or payload.quantity).strip() or extracted["order_quantity"]
    rate = payload.rate.strip() or extracted["rate"]
    quality = payload.quality.strip() or extracted["quality"]
    time_due = (payload.time_due or payload.target_date).strip() or extracted["time_due"]
    order_size = payload.order_size.strip() or extracted["order_size"]
    service_needed = (payload.service_needed or payload.product_interest).strip() or extracted["service_needed"]
    delivery_through = payload.delivery_through.strip() or extracted["delivery_through"]
    intent = payload.intent.strip() or ("custom_order" if quantity or quality else "faq")
    sentiment = payload.sentiment.strip().lower() if payload.sentiment.strip().lower() in ("positive", "neutral", "negative", "urgent") else "neutral"
    summary = payload.summary.strip() or f"{score} lead ({service_needed or 'Inquiry'}) synced to Google Sheets."
    now_iso = payload.received_at.strip() or datetime.now(timezone.utc).isoformat()
    msg_wamid = payload.message_id.strip() or f"n8n_sheet_{uuid.uuid4().hex[:14]}"
    direction = payload.direction.strip().lower() if payload.direction.strip().lower() in ("inbound", "outbound") else "inbound"
    source = "echo" if direction == "outbound" else "live"

    if pool.is_open:
        async with pool.connection() as conn:
            ws_ctx: Any = nullcontext()
            if payload.workspace_email.strip() or payload.business_number.strip():
                ws_row = await resolve_workspace_for_webhook(
                    conn,
                    workspace_email=payload.workspace_email.strip(),
                    business_phone=payload.business_number.strip(),
                )
                if ws_row and ws_row.get("email"):
                    ws_ctx = bind_workspace(ws_row["email"], ws_row)
            with ws_ctx:
                contact_id = await _upsert_contact(conn, canonical_phone, final_sender or client_name or None)
                if payload.message.strip():
                    async with conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO messages (
                                wamid, contact_id, direction, source, raw_type, body, delivery_status, sent_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, 'received', %s)
                            ON CONFLICT (wamid) DO NOTHING
                            """,
                            (msg_wamid, contact_id, direction, source, payload.message_type or "text", payload.message.strip(), now_iso),
                        )
                plan = followup_plan_for(score)
                stage_val = payload.stage if payload.stage in ("Interested", "Negotiating", "Converted", "Lost") else "Interested"
                from app.services.order_router import upsert_contact_order_lead

                route_res = await upsert_contact_order_lead(
                    conn,
                    contact_id=contact_id,
                    source="whatsapp",
                    score=score,
                    stage=stage_val,
                    followup_plan=plan,
                    product_interest=service_needed,
                    service_needed=service_needed,
                    client_name=client_name,
                    sender_name=final_sender,
                    quantity=quantity,
                    order_size=order_size,
                    rate=rate,
                    quality=quality,
                    target_date=time_due,
                    delivery_through=delivery_through,
                    latest_intent=intent,
                    latest_sentiment=sentiment,
                    keywords=payload.keywords or [],
                    urgency=urgency,
                    insight_summary=summary,
                    notes=payload.notes.strip() or None,
                    message_text=payload.message.strip(),
                    last_interaction_at=now_iso,
                    preserve_paused_existing=True,
                    mark_synced=True,
                )
                analysis_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                await record_analysis_metrics(
                    conn,
                    analysis_ms=analysis_ms,
                    phone=canonical_phone,
                    score=score,
                    service_needed=str(service_needed or "Inquiry"),
                    message_preview=payload.message.strip(),
                    source="n8n_ingest",
                )
                await conn.commit()

                sheet_res = await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=False)
                return {
                    "status": "stored",
                    "workspace_email": current_workspace_email(),
                    "score": score,
                    "order_action": route_res.get("action"),
                    "order_number": route_res.get("order_number"),
                    "order_label": route_res.get("order_label"),
                    "paused_preserved": route_res.get("paused_preserved"),
                    "lead_id": route_res.get("lead_id"),
                    "analysis_ms": analysis_ms,
                    "extracted": {
                        "score": score,
                        "client_name": client_name,
                        "sender_name": final_sender,
                        "phone": canonical_phone,
                        "order_quantity": quantity or "",
                        "rate": rate or "",
                        "quality": quality or "",
                        "time_due": time_due or "",
                        "order_size": order_size or "",
                        "service_needed": service_needed or "",
                        "delivery_through": delivery_through or "",
                    },
                    "google_sheet": {
                        "status": sheet_res.get("status"),
                        "transport": sheet_res.get("transport"),
                        "rows_synced": sheet_res.get("rows_synced"),
                        "google_sheet_url": sheet_res.get("google_sheet_url"),
                    },
                    "analysis": sheet_res.get("analysis") or {},
                }

    return {
        "status": "stored",
        "score": score,
        "extracted": {
            "score": score,
            "client_name": client_name,
            "sender_name": final_sender,
            "phone": canonical_phone,
            "order_quantity": quantity or "",
            "rate": rate or "",
            "quality": quality or "",
            "time_due": time_due or "",
            "order_size": order_size or "",
            "service_needed": service_needed or "",
            "delivery_through": delivery_through or "",
        },
        "google_sheet": get_sheets_transport_info(),
        "analysis": analyze_lead_dicts([], []),
    }


@router.post("/apps-script-edit")
async def receive_apps_script_edit(payload: AppsScriptEditWebhookRequest) -> dict[str, Any]:
    """Receive instant `onEdit` updates pushed from Google Sheet Apps Script back to DB."""
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")

    async with pool.connection() as conn:
        ws_ctx: Any = nullcontext()
        if payload.workspace_email.strip() or payload.google_sheet_id.strip():
            ws_row = await resolve_workspace_for_webhook(
                conn,
                workspace_email=payload.workspace_email.strip(),
                sheet_id=payload.google_sheet_id.strip(),
            )
            if ws_row and ws_row.get("email"):
                ws_ctx = bind_workspace(ws_row["email"], ws_row)
        with ws_ctx:
            expected = (str(workspace_setting("google_apps_script_secret", "") or "") or settings.google_apps_script_secret or settings.n8n_webhook_secret or "").strip()
            if expected and not (payload.secret and hmac.compare_digest(payload.secret.strip(), expected)):
                raise HTTPException(status_code=401, detail="Invalid Apps Script secret")
            applied = await apply_sheet_edits_to_db(conn, [payload.row], baseline_by_phone=None)
            if applied:
                lead_dicts, _ = await fetch_db_leads_and_messages(conn)
                from app.services.sheets import _EDITABLE_SHEET_TO_DB, _normalize_phone_key

                new_baseline = {
                    (_normalize_phone_key(r.get("Phone Number", "")) or r.get("Lead ID", "")): {
                        col: r.get(col, "") for col in _EDITABLE_SHEET_TO_DB
                    }
                    for r in lead_dicts
                    if r.get("Phone Number") or r.get("Lead ID")
                }
                await _set_setting_json(conn, scoped_setting_key("google_sheet_last_snapshot"), new_baseline)
            await conn.commit()
    return {"status": "ok", "edits_applied": applied}


@router.get("/apps-script-code", dependencies=[Depends(require_owner)])
async def get_apps_script_code() -> dict[str, Any]:
    """Return personalized Code.gs script for pasting into the Google Sheet."""
    script_file = Path(__file__).resolve().parents[3] / "automation" / "google_sheets_apps_script.gs"
    source = script_file.read_text(encoding="utf-8") if script_file.exists() else ""
    info = get_sheets_transport_info()
    secret = (str(workspace_setting("google_apps_script_secret", "") or "") or settings.google_apps_script_secret or settings.n8n_webhook_secret or "smartlead_sheets_secret").strip()
    tunnel_base = (settings.n8n_public_url or os.getenv("N8N_PUBLIC_URL", "")).strip().rstrip("/")
    feed_url = f"{tunnel_base}/webhook/openwa-sheets-feed" if tunnel_base else f"{settings.n8n_base_url.rstrip('/')}/webhook/openwa-sheets-feed"
    edit_url = f"{tunnel_base}/webhook/openwa-sheets-edit" if tunnel_base else ""
    rollover_url = f"{tunnel_base}/webhook/openwa-sheets-rollover" if tunnel_base else ""
    source = (
        source.replace("REPLACE_WITH_GOOGLE_APPS_SCRIPT_SECRET", secret)
        .replace("REPLACE_WITH_SMARTLEAD_FEED_URL", feed_url)
        .replace("REPLACE_WITH_SMARTLEAD_EDIT_URL", edit_url)
        .replace("REPLACE_WITH_SMARTLEAD_ROLLOVER_URL", rollover_url)
    )
    return {
        "google_sheet_id": info["google_sheet_id"],
        "google_sheet_url": info["google_sheet_url"],
        "shared_secret": secret,
        "feed_url": feed_url,
        "edit_url": edit_url,
        "rollover_url": rollover_url,
        "code": source,
    }


@router.get("/verification/status", dependencies=[Depends(require_owner)])
async def get_daily_verification_status() -> dict[str, Any]:
    """Return Old vs New daily Google Sheet verification status, diffs, history, and export links."""
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")
    async with pool.connection() as conn:
        bundle = await get_verification_report_bundle(conn)
    info = get_sheets_transport_info()
    sheet_id = info["google_sheet_id"]
    return {
        "status": "ok",
        "google_sheet_id": sheet_id,
        "google_sheet_url": info["google_sheet_url"],
        "google_sheet_xlsx_export_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx" if sheet_id else "",
        "google_sheet_csv_export_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid=0" if sheet_id else "",
        "old_tab": info["old_tab"],
        "verification_tab": info["verification_tab"],
        **bundle,
    }


@router.post("/daily-rollover", dependencies=[Depends(_verify_owner_or_n8n)])
async def trigger_daily_sheet_rollover(
    force: bool = Query(default=True),
    sync_google_sheet: bool = Query(default=True),
) -> dict[str, Any]:
    """Archive Old Sheet, refresh New Sheet for today, compute verification diff, and sync Google Sheets."""
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")
    async with pool.connection() as conn:
        rollover_res = await run_daily_verification_rollover(conn, force=force)
        sync_res: dict[str, Any] = {}
        if sync_google_sheet:
            sync_res = await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=True)
    return {
        "status": "ok",
        **rollover_res,
        "sheet_sync": sync_res,
    }


@router.get("/verification/download", dependencies=[Depends(require_owner)])
async def download_verification_artifact(
    which: Literal["old", "new", "diff", "bundle", "old_xlsx", "new_xlsx", "comparison_xlsx"] = Query(default="bundle"),
    kind: Literal["leads", "messages", "analytics"] = Query(default="leads"),
) -> Response:
    """Download Old/New Sheet CSV or XLSX, Old-vs-New Diff CSV/XLSX, or Complete Verification ZIP."""
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")
    async with pool.connection() as conn:
        bundle = await get_verification_report_bundle(conn)

    old_meta = bundle.get("old_snapshot") or {}
    new_meta = bundle.get("new_snapshot") or {}
    old_lbl = str(old_meta.get("label") or "old")
    new_lbl = str(new_meta.get("label") or "new")

    if which == "bundle":
        zip_bytes = build_verification_zip_bytes(bundle)
        fname = f"SmartLead-Verification-Old-{old_lbl}_vs_New-{new_lbl}.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    if which in ("old_xlsx", "new_xlsx"):
        meta_x = old_meta if which == "old_xlsx" else new_meta
        lbl_x = old_lbl if which == "old_xlsx" else new_lbl
        tag_x = "OLD" if which == "old_xlsx" else "NEW"
        xlsx_bytes = build_single_snapshot_xlsx_bytes(meta_x)
        fname = f"SmartLead-{tag_x}-Sheet-{lbl_x}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    if which == "comparison_xlsx":
        xlsx_bytes = build_verification_comparison_xlsx_bytes(bundle)
        fname = f"SmartLead-Verification-Comparison-{old_lbl}_vs_{new_lbl}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    if which == "diff":
        import csv
        import io

        diff = bundle.get("diff") or {}
        headers = ["Status", "Phone Number", "Client Name", "Lead Score", "Service Needed", "Stage", "Changes"]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for r in diff.get("diff_rows") or []:
            writer.writerow([r.get(h, "") for h in headers])
        fname = f"SmartLead-Verification-Diff-{old_lbl}_vs_{new_lbl}.csv"
        return PlainTextResponse(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    meta = old_meta if which == "old" else new_meta
    lbl = old_lbl if which == "old" else new_lbl
    key_map = {
        "leads": ("leads_csv", "WhatsAppLeads"),
        "messages": ("messages_csv", "WhatsAppMessages"),
        "analytics": ("analytics_csv", "AnalyticsSummary"),
    }
    src_key, tab_prefix = key_map[kind]
    csv_path = Path(str(meta.get(src_key) or ""))
    if not csv_path.exists():
        raise HTTPException(status_code=404, detail=f"{which} {kind} snapshot file not found")
    fname = f"SmartLead-{which.upper()}-{tab_prefix}-{lbl}.csv"
    return Response(
        content=csv_path.read_bytes(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
