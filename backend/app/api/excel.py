"""Microsoft Excel Online OAuth2 (Device Code + Redirect), workbook provisioning & sync endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.auth import require_owner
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
