"""Microsoft Excel Online OAuth2 (Device Code + Redirect), workbook provisioning & sync endpoints."""

import hmac
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from app.auth import authenticate_owner_token, require_owner, security
from app.config import settings
from app.db import pool
from app.services.env_sync import persist_env_updates
from app.services.excel_online import (
    EXCEL_COLUMNS,
    ExcelPersonalAccountError,
    ExcelSyncError,
    excel_online_service,
    generate_fernet_key,
)
from app.services.excel_workbook import (
    analyze_excel_workbook,
    rebuild_workbook_from_db_rows,
    resolve_local_excel_path,
    upsert_lead_entry_to_excel,
)
from app.services.lead_extractor import extract_lead_order_fields
from app.services.scoring import followup_plan_for
from app.services.sheets import sync_google_sheet_bidirectional
from app.workers.history_import import _upsert_contact
from app.workers.message_worker import _enqueue_job, _process_sync_excel

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/excel", tags=["excel-online"])


class ExcelConfigureRequest(BaseModel):
    excel_sync_enabled: bool = True
    excel_client_id: str = Field("", max_length=200)
    excel_tenant_id: str = Field("", max_length=120)
    excel_token_encryption_key: str = Field("", max_length=200)
    excel_workbook_path: str = Field("", max_length=300)
    excel_table_name: str = Field("", max_length=120)
    # Optional aliases supported for MS_* clients
    ms_client_id: str = Field("", max_length=200)
    ms_client_secret: str = Field("", max_length=400)
    ms_tenant_id: str = Field("", max_length=120)
    ms_redirect_uri: str = Field("http://localhost:8000/integrations/excel/callback", max_length=400)
    ms_refresh_token: str = Field("", max_length=2000)
    ms_excel_file_path: str = Field("", max_length=300)
    ms_excel_table_name: str = Field("", max_length=120)
    auto_generate_encryption_key: bool = True


class DeviceCodeRequest(BaseModel):
    device_code: str = Field(min_length=10, max_length=4096)


class SyncPendingRequest(BaseModel):
    limit: int = Field(100, ge=1, le=500)
    include_failed: bool = True
    run_now: bool = True


class N8NExcelIngestRequest(BaseModel):
    phone: str = Field(..., min_length=4, max_length=32)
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


async def _sync_db_to_local_excel(conn: Any) -> dict[str, Any]:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT
                l.id, l.contact_id, c.phone, c.name, l.source, l.score, l.stage,
                l.client_name, l.sender_name, l.product_interest, l.service_needed,
                l.quantity, l.order_size, l.rate, l.quality, l.target_date,
                l.delivery_through, l.latest_intent, l.latest_sentiment, l.urgency,
                l.insight_summary, l.notes, l.last_interaction_at, l.updated_at,
                (
                    SELECT m.body FROM messages m
                    WHERE m.contact_id = l.contact_id
                    ORDER BY m.sent_at DESC LIMIT 1
                ) AS last_message_body
            FROM leads l
            JOIN contacts c ON c.id = l.contact_id
            ORDER BY COALESCE(l.last_interaction_at, l.updated_at) DESC
            LIMIT 1000
            """
        )
        lead_rows = await cur.fetchall()
        await cur.execute(
            """
            SELECT
                m.id, m.wamid, m.body, m.raw_type, m.direction, m.sent_at,
                c.phone, c.name AS customer_name,
                l.client_name, l.sender_name, l.score AS lead_score,
                l.quantity, l.rate, l.quality, l.target_date, l.order_size,
                l.service_needed, l.delivery_through
            FROM messages m
            JOIN contacts c ON c.id = m.contact_id
            LEFT JOIN leads l ON l.contact_id = c.id
            ORDER BY m.sent_at ASC
            LIMIT 2000
            """
        )
        msg_rows = await cur.fetchall()
    return rebuild_workbook_from_db_rows(lead_rows, msg_rows)


@router.get("/status", dependencies=[Depends(require_owner)])
async def excel_status() -> dict[str, Any]:
    counts = {"pending": 0, "synced": 0, "failed": 0, "skipped": 0}
    recent_errors: list[dict[str, Any]] = []
    conn_info = await excel_online_service.is_connected_db()

    if pool.is_open:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT COALESCE(ems.status, m.excel_sync_status, 'pending') AS st, COUNT(*) AS cnt
                    FROM messages m
                    LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
                    GROUP BY COALESCE(ems.status, m.excel_sync_status, 'pending')
                    """
                )
                for row in await cur.fetchall():
                    key = str(row.get("st") or "pending")
                    counts[key] = int(row.get("cnt") or 0)

                await cur.execute(
                    """
                    SELECT m.id, m.wamid, c.phone,
                           COALESCE(ems.last_error, m.excel_last_error) AS excel_last_error,
                           COALESCE(ems.attempts, m.excel_sync_attempts) AS excel_sync_attempts,
                           m.sent_at
                    FROM messages m
                    JOIN contacts c ON c.id = m.contact_id
                    LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
                    WHERE COALESCE(ems.status, m.excel_sync_status, 'pending') = 'failed'
                    ORDER BY m.sent_at DESC LIMIT 5
                    """
                )
                recent_errors = await cur.fetchall()

    return {
        "excel_sync_enabled": bool(settings.excel_sync_enabled),
        "oauth_app_configured": excel_online_service.is_oauth_app_configured(),
        "has_encryption_key": excel_online_service.has_encryption_key(),
        "connected": conn_info["connected"],
        "connected_at": conn_info.get("connected_at"),
        "account_email": conn_info.get("account_email", ""),
        "excel_tenant_id": settings.effective_excel_tenant_id,
        "workbook": settings.effective_excel_workbook_path,
        "table": settings.effective_excel_table_name,
        "ms_tenant_id": settings.effective_excel_tenant_id,
        "ms_redirect_uri": settings.ms_redirect_uri,
        "ms_excel_file_path": settings.effective_excel_workbook_path,
        "ms_excel_table_name": settings.effective_excel_table_name,
        "columns": list(EXCEL_COLUMNS),
        "sync_counts": counts,
        "recent_errors": recent_errors,
    }


@router.post("/configure", dependencies=[Depends(require_owner)])
async def configure_excel(payload: ExcelConfigureRequest) -> dict[str, Any]:
    client_id = (payload.excel_client_id or payload.ms_client_id).strip()
    tenant_id = (payload.excel_tenant_id or payload.ms_tenant_id or "organizations").strip()
    workbook_path = (payload.excel_workbook_path or payload.ms_excel_file_path or "WA-SmartLead-Messages.xlsx").strip()
    table_name = (payload.excel_table_name or payload.ms_excel_table_name or "WhatsAppMessages").strip()

    updates: dict[str, str] = {
        "EXCEL_SYNC_ENABLED": "true" if payload.excel_sync_enabled else "false",
        "EXCEL_TENANT_ID": tenant_id,
        "MS_TENANT_ID": tenant_id,
        "MS_REDIRECT_URI": payload.ms_redirect_uri.strip() or "http://localhost:8000/integrations/excel/callback",
        "EXCEL_WORKBOOK_PATH": workbook_path,
        "MS_EXCEL_FILE_PATH": workbook_path,
        "EXCEL_TABLE_NAME": table_name,
        "MS_EXCEL_TABLE_NAME": table_name,
    }
    if client_id:
        updates["EXCEL_CLIENT_ID"] = client_id
        updates["MS_CLIENT_ID"] = client_id
    if payload.ms_client_secret.strip():
        updates["MS_CLIENT_SECRET"] = payload.ms_client_secret.strip()
    if payload.excel_token_encryption_key.strip():
        updates["EXCEL_TOKEN_ENCRYPTION_KEY"] = payload.excel_token_encryption_key.strip()
    elif payload.auto_generate_encryption_key and not settings.excel_token_encryption_key.strip():
        updates["EXCEL_TOKEN_ENCRYPTION_KEY"] = generate_fernet_key()
    if payload.ms_refresh_token.strip():
        updates["MS_REFRESH_TOKEN"] = payload.ms_refresh_token.strip()

    written = persist_env_updates(updates)
    excel_online_service._cached_access_token = ""
    excel_online_service._cached_expires_at = 0.0
    conn_info = await excel_online_service.is_connected_db()
    return {
        "status": "updated",
        "excel_sync_enabled": settings.excel_sync_enabled,
        "oauth_app_configured": excel_online_service.is_oauth_app_configured(),
        "has_encryption_key": excel_online_service.has_encryption_key(),
        "connected": conn_info["connected"],
        "updated_files": written,
    }


@router.post("/device-code", dependencies=[Depends(require_owner)])
async def start_microsoft_device_code() -> dict[str, Any]:
    """Start Microsoft OAuth2 Device Code login (`Files.ReadWrite` + `User.Read`)."""
    try:
        data = await excel_online_service.start_device_login()
        return {
            key: data.get(key)
            for key in (
                "user_code",
                "device_code",
                "verification_uri",
                "verification_uri_complete",
                "message",
                "expires_in",
                "interval",
            )
        }
    except ExcelSyncError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/complete-device-login", dependencies=[Depends(require_owner)])
async def complete_microsoft_device_login(payload: DeviceCodeRequest) -> dict[str, Any]:
    """Complete Microsoft Device Code login and store Fernet-encrypted token in DB."""
    try:
        if not excel_online_service.has_encryption_key():
            persist_env_updates({"EXCEL_TOKEN_ENCRYPTION_KEY": generate_fernet_key()})
        return await excel_online_service.complete_device_login(payload.device_code)
    except ExcelSyncError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/auth-url", dependencies=[Depends(require_owner)])
async def get_microsoft_auth_url(state: str = Query(default="smartlead_excel")) -> dict[str, str]:
    try:
        url = excel_online_service.build_auth_url(state=state)
        return {"auth_url": url, "redirect_uri": settings.ms_redirect_uri}
    except ExcelSyncError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/callback", response_class=HTMLResponse)
async def microsoft_oauth_callback(
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
) -> HTMLResponse:
    """Delegated OAuth web callback storing encrypted refresh token exclusively on backend."""
    if error:
        return HTMLResponse(f"<h2>Microsoft Authorization Failed</h2><p>{error_description or error}</p>", status_code=400)
    if not code:
        return HTMLResponse("<h2>Missing authorization code.</h2>", status_code=400)

    try:
        tok = await excel_online_service.exchange_code_for_tokens(code)
    except ExcelSyncError as exc:
        return HTMLResponse(f"<h2>OAuth Token Exchange Error</h2><p>{exc}</p>", status_code=400)

    if tok.get("refresh_token") and not excel_online_service.has_encryption_key():
        persist_env_updates({"MS_REFRESH_TOKEN": tok["refresh_token"]})

    acct_warn = ""
    if tok.get("is_personal_account"):
        acct_warn = (
            "<p style='color:#d97706;'><strong>Warning:</strong> You signed in with a personal Outlook/OneDrive account. "
            "Microsoft Graph Excel Workbook APIs require a Microsoft 365 Work/School (OneDrive for Business or SharePoint) account.</p>"
        )

    return HTMLResponse(
        f"""
        <html><body style='font-family:sans-serif;padding:24px;'>
            <h2>Microsoft Excel Online Connected</h2>
            <p>Account: <strong>{tok.get('account_email') or 'Authorized Microsoft User'}</strong></p>
            <p>Refresh token encrypted and stored securely on the backend.</p>
            {acct_warn}
            <p>Return to SmartLead → <strong>WhatsApp Inbox</strong> and click <strong>Create / Verify Excel Workbook</strong>.</p>
        </body></html>
        """
    )


@router.post("/provision-workbook", dependencies=[Depends(require_owner)])
async def provision_excel_workbook() -> dict[str, Any]:
    try:
        return await excel_online_service.ensure_workbook_and_table()
    except ExcelPersonalAccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExcelSyncError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/sync-pending", dependencies=[Depends(require_owner)])
async def sync_pending_messages(payload: SyncPendingRequest | None = None) -> dict[str, Any]:
    req = payload or SyncPendingRequest()
    statuses = ("pending", "failed") if req.include_failed else ("pending",)
    placeholders = ", ".join(["%s"] * len(statuses))

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT m.id
                FROM messages m
                LEFT JOIN excel_message_sync ems ON ems.message_id = m.id
                WHERE COALESCE(ems.status, m.excel_sync_status, 'pending') IN ({placeholders})
                ORDER BY m.sent_at ASC
                LIMIT %s
                """,
                (*statuses, req.limit),
            )
            rows = await cur.fetchall()
            msg_ids = [str(r["id"]) for r in rows]

        if not req.run_now:
            for mid in msg_ids:
                await _enqueue_job(conn, "sync_excel_message", {"message_id": mid})
            await conn.commit()
            return {
                "status": "queued",
                "count": len(msg_ids),
                "queued_count": len(msg_ids),
                "synced": 0,
                "failed": 0,
                "pending": len(msg_ids),
            }

    synced = 0
    failed = 0
    pending = 0
    last_error: str | None = None

    for mid in msg_ids:
        async with pool.connection() as conn:
            try:
                res = await _process_sync_excel(conn, {"message_id": mid})
                await conn.commit()
                st = res.get("status")
                if st == "synced":
                    synced += 1
                elif st == "failed":
                    failed += 1
                    if res.get("reason"):
                        last_error = str(res["reason"])
                elif st == "pending":
                    pending += 1
                    if res.get("reason"):
                        last_error = str(res["reason"])
            except Exception as exc:
                await conn.commit()
                failed += 1
                last_error = str(exc)

    return {
        "status": "completed",
        "count": len(msg_ids),
        "processed": len(msg_ids),
        "synced": synced,
        "failed": failed,
        "pending": pending,
        "last_error": last_error,
    }


@router.post("/n8n-ingest", dependencies=[Depends(_verify_owner_or_n8n)])
async def ingest_n8n_excel_entry(payload: N8NExcelIngestRequest) -> dict[str, Any]:
    """Receive WhatsApp entry from n8n, enrich lead/order fields, save to Excel (.xlsx) & DB, and analyze."""
    sender = (payload.sender_name or payload.name or "").strip() or None
    extracted = extract_lead_order_fields(
        payload.message,
        sender_name=sender,
        explicit_client_name=payload.client_name or None,
    )

    score = payload.score.strip() if payload.score.strip() in ("Hot", "Warm", "Cold") else extracted["score"]
    client_name = (payload.client_name or extracted.get("client_name") or sender or payload.phone).strip()
    sender_name = (sender or client_name or payload.phone).strip()
    quantity = (payload.order_quantity or payload.quantity or extracted.get("order_quantity") or "").strip() or None
    rate = (payload.rate or extracted.get("rate") or "").strip() or None
    quality = (payload.quality or extracted.get("quality") or "").strip() or None
    time_due = (payload.time_due or payload.target_date or extracted.get("time_due") or "").strip() or None
    order_size = (payload.order_size or extracted.get("order_size") or "").strip() or None
    service_needed = (
        payload.service_needed or payload.product_interest or extracted.get("service_needed") or ""
    ).strip() or None
    delivery_through = (payload.delivery_through or extracted.get("delivery_through") or "").strip() or None
    urgency = payload.urgency.strip().lower() if payload.urgency.strip().lower() in ("low", "medium", "high") else extracted["urgency"]
    intent = (payload.intent or "custom_order").strip() or "custom_order"
    sentiment = (payload.sentiment or "neutral").strip() or "neutral"
    summary = (payload.summary or f"{score} lead ({intent}) via n8n Excel pipeline.").strip()
    plan = followup_plan_for(score)  # type: ignore[arg-type]
    now_iso = payload.received_at.strip() or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    msg_wamid = payload.message_id.strip() or f"n8n.excel.{uuid.uuid4().hex[:10]}"

    canonical_phone = payload.phone.strip()
    digits = "".join(ch for ch in canonical_phone if ch.isdigit())
    if len(digits) >= 7:
        canonical_phone = f"+{digits}"

    if pool.is_open:
        async with pool.connection() as conn:
            contact_id = await _upsert_contact(conn, canonical_phone, sender_name)
            if payload.message.strip():
                direction = "outbound" if payload.direction.strip().lower() == "outbound" else "inbound"
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                        VALUES (%s, %s, %s, 'live', %s, %s, %s)
                        ON CONFLICT (wamid) DO NOTHING
                        """,
                        (
                            msg_wamid,
                            contact_id,
                            direction,
                            payload.message.strip(),
                            payload.message_type.strip() or "text",
                            now_iso,
                        ),
                    )
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT COUNT(*) AS total_cnt,
                           SUM(CASE WHEN direction = 'inbound' THEN 1 ELSE 0 END) AS in_cnt,
                           SUM(CASE WHEN direction = 'outbound' THEN 1 ELSE 0 END) AS out_cnt
                    FROM messages WHERE contact_id = %s
                    """,
                    (contact_id,),
                )
                cnt_row = await cur.fetchone() or {}
                total_cnt = max(1, int(cnt_row.get("total_cnt") or 0))
                in_cnt = max(1 if payload.direction != "outbound" else 0, int(cnt_row.get("in_cnt") or 0))
                out_cnt = int(cnt_row.get("out_cnt") or 0)

                stage_val = payload.stage.strip() if payload.stage.strip() in ("Interested", "Negotiating", "Converted", "Lost") else "Interested"
                await cur.execute(
                    """
                    INSERT INTO leads (
                        contact_id, source, score, stage, followup_plan,
                        product_interest, service_needed, client_name, sender_name,
                        quantity, order_size, rate, quality, target_date, delivery_through,
                        latest_intent, latest_sentiment, keywords, urgency, insight_summary,
                        notes, message_count, inbound_count, outbound_count,
                        last_interaction_at, last_synced_at
                    )
                    VALUES (%s, 'whatsapp', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (contact_id) DO UPDATE SET
                        score = CASE
                            WHEN leads.score = 'Hot' OR EXCLUDED.score = 'Hot' THEN 'Hot'
                            WHEN leads.score = 'Warm' OR EXCLUDED.score = 'Warm' THEN 'Warm'
                            ELSE EXCLUDED.score
                        END,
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
                        notes = COALESCE(NULLIF(EXCLUDED.notes, ''), leads.notes),
                        message_count = EXCLUDED.message_count,
                        inbound_count = EXCLUDED.inbound_count,
                        outbound_count = EXCLUDED.outbound_count,
                        last_interaction_at = EXCLUDED.last_interaction_at,
                        last_synced_at = NOW(),
                        updated_at = NOW()
                    """,
                    (
                        contact_id,
                        score,
                        stage_val,
                        plan,
                        service_needed,
                        service_needed,
                        client_name,
                        sender_name,
                        quantity,
                        order_size,
                        rate,
                        quality,
                        time_due,
                        delivery_through,
                        intent,
                        sentiment,
                        payload.keywords or [],
                        urgency,
                        summary,
                        payload.notes.strip() or None,
                        total_cnt,
                        in_cnt,
                        out_cnt,
                        now_iso,
                    ),
                )
            await conn.commit()

    excel_res: dict[str, Any] = {"status": "disabled", "reason": "Excel auto-sync disabled; Google Sheet is primary."}
    if settings.excel_sync_enabled:
        excel_res = upsert_lead_entry_to_excel(
            lead_row={
                "score": score,
                "client_name": client_name,
                "sender_name": sender_name,
                "phone": canonical_phone,
                "order_quantity": quantity or "",
                "rate": rate or "",
                "quality": quality or "",
                "time_due": time_due or "",
                "order_size": order_size or "",
                "service_needed": service_needed or "",
                "delivery_through": delivery_through or "",
                "stage": payload.stage or "Interested",
                "urgency": urgency,
                "intent": intent,
                "summary": payload.notes.strip() or summary,
                "last_message": payload.message.strip(),
                "updated_at": now_iso,
            },
            message_row={
                "message_id": msg_wamid,
                "message": payload.message.strip(),
                "message_type": payload.message_type,
                "direction": payload.direction,
                "received_at": now_iso,
            },
        )
    if pool.is_open and settings.google_sheet_auto_sync_enabled and settings.google_sheet_id.strip():
        try:
            async with pool.connection() as conn:
                await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=False)
        except Exception as exc:
            logger.warning("Google Sheet fallback sync skipped: %s", exc)
    return {
        "status": "stored",
        "score": score,
        "extracted": {
            "score": score,
            "client_name": client_name,
            "sender_name": sender_name,
            "phone": canonical_phone,
            "order_quantity": quantity or "",
            "rate": rate or "",
            "quality": quality or "",
            "time_due": time_due or "",
            "order_size": order_size or "",
            "service_needed": service_needed or "",
            "delivery_through": delivery_through or "",
        },
        "excel": excel_res,
        "analysis": analyze_excel_workbook() if settings.excel_sync_enabled else {},
    }


@router.get("/leads-analysis", dependencies=[Depends(require_owner)])
async def get_excel_leads_analysis(refresh: bool = Query(default=False)) -> dict[str, Any]:
    """Return structured analytics read directly from the Excel (.xlsx) leads workbook."""
    path = resolve_local_excel_path()
    if pool.is_open and (refresh or not path.exists()):
        async with pool.connection() as conn:
            await _sync_db_to_local_excel(conn)
    return analyze_excel_workbook()


@router.post("/sync-local", dependencies=[Depends(require_owner)])
async def sync_db_to_local_excel_endpoint() -> dict[str, Any]:
    """Sync all SmartLead database leads & messages to local Excel (`WA-SmartLead-Leads.xlsx`) and analyze."""
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")
    async with pool.connection() as conn:
        sync_info = await _sync_db_to_local_excel(conn)
    return {
        "status": "synced",
        **sync_info,
        "analysis": analyze_excel_workbook(),
    }


@router.get("/download", dependencies=[Depends(require_owner)])
async def download_local_excel_workbook() -> FileResponse:
    """Download the live formatted Excel (.xlsx) workbook (`WhatsAppLeads`, `WhatsAppMessages`, `LeadAnalysisSummary`)."""
    path = resolve_local_excel_path()
    if pool.is_open and not path.exists():
        async with pool.connection() as conn:
            await _sync_db_to_local_excel(conn)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Excel workbook has not been generated yet.")
    return FileResponse(
        path=str(path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=path.name,
    )
