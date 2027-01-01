"""Microsoft Excel Online OAuth2, workbook provisioning & sync endpoints."""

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
)
from app.workers.message_worker import _enqueue_job, _process_sync_excel

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/excel", tags=["excel-online"])


class ExcelConfigureRequest(BaseModel):
    excel_sync_enabled: bool = True
    ms_client_id: str = Field("", max_length=200)
    ms_client_secret: str = Field("", max_length=400)
    ms_tenant_id: str = Field("organizations", max_length=120)
    ms_redirect_uri: str = Field("http://localhost:8000/integrations/excel/callback", max_length=400)
    ms_refresh_token: str = Field("", max_length=2000)
    ms_excel_file_path: str = Field("WA-SmartLead-Messages.xlsx", min_length=1, max_length=300)
    ms_excel_table_name: str = Field("WhatsAppMessages", min_length=1, max_length=120)


class SyncPendingRequest(BaseModel):
    limit: int = Field(50, ge=1, le=200)
    include_failed: bool = True
    run_now: bool = True


@router.get("/status", dependencies=[Depends(require_owner)])
async def excel_status() -> dict[str, Any]:
    counts = {"pending": 0, "synced": 0, "failed": 0, "skipped": 0}
    recent_errors: list[dict[str, Any]] = []
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT excel_sync_status AS st, COUNT(*) AS cnt FROM messages GROUP BY excel_sync_status"
            )
            for row in await cur.fetchall():
                key = str(row.get("st") or "pending")
                counts[key] = int(row.get("cnt") or 0)

            await cur.execute(
                """
                SELECT m.id, m.wamid, c.phone, m.excel_last_error, m.excel_sync_attempts, m.sent_at
                FROM messages m
                JOIN contacts c ON c.id = m.contact_id
                WHERE m.excel_sync_status = 'failed'
                ORDER BY m.sent_at DESC LIMIT 5
                """
            )
            recent_errors = await cur.fetchall()

    return {
        "excel_sync_enabled": bool(settings.excel_sync_enabled),
        "oauth_app_configured": excel_online_service.is_oauth_app_configured(),
        "connected": excel_online_service.is_connected(),
        "ms_tenant_id": settings.ms_tenant_id,
        "ms_redirect_uri": settings.ms_redirect_uri,
        "ms_excel_file_path": settings.ms_excel_file_path,
        "ms_excel_table_name": settings.ms_excel_table_name,
        "columns": list(EXCEL_COLUMNS),
        "sync_counts": counts,
        "recent_errors": recent_errors,
    }


@router.post("/configure", dependencies=[Depends(require_owner)])
async def configure_excel(payload: ExcelConfigureRequest) -> dict[str, Any]:
    updates: dict[str, str] = {
        "EXCEL_SYNC_ENABLED": "true" if payload.excel_sync_enabled else "false",
        "MS_TENANT_ID": payload.ms_tenant_id.strip() or "organizations",
        "MS_REDIRECT_URI": payload.ms_redirect_uri.strip() or "http://localhost:8000/integrations/excel/callback",
        "MS_EXCEL_FILE_PATH": payload.ms_excel_file_path.strip(),
        "MS_EXCEL_TABLE_NAME": payload.ms_excel_table_name.strip(),
    }
    if payload.ms_client_id.strip():
        updates["MS_CLIENT_ID"] = payload.ms_client_id.strip()
    if payload.ms_client_secret.strip():
        updates["MS_CLIENT_SECRET"] = payload.ms_client_secret.strip()
    if payload.ms_refresh_token.strip():
        updates["MS_REFRESH_TOKEN"] = payload.ms_refresh_token.strip()

    written = persist_env_updates(updates)
    excel_online_service._cached_access_token = ""
    excel_online_service._cached_expires_at = 0.0
    return {
        "status": "updated",
        "excel_sync_enabled": settings.excel_sync_enabled,
        "oauth_app_configured": excel_online_service.is_oauth_app_configured(),
        "connected": excel_online_service.is_connected(),
        "updated_files": written,
    }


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
    """Delegated OAuth callback storing `MS_REFRESH_TOKEN` exclusively on the backend."""
    if error:
        msg = error_description or error
        return HTMLResponse(
            f"<h2>Microsoft Authorization Failed</h2><p>{msg}</p>",
            status_code=400,
        )
    if not code:
        return HTMLResponse("<h2>Missing authorization code.</h2>", status_code=400)

    try:
        tok = await excel_online_service.exchange_code_for_tokens(code)
    except ExcelSyncError as exc:
        return HTMLResponse(f"<h2>OAuth Token Exchange Error</h2><p>{exc}</p>", status_code=400)

    if tok.get("refresh_token"):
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
            <p>Refresh token stored securely on the backend.</p>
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
                SELECT id FROM messages
                WHERE excel_sync_status IN ({placeholders})
                ORDER BY sent_at ASC
                LIMIT %s
                """,
                (*statuses, req.limit),
            )
            rows = await cur.fetchall()
            msg_ids = [str(r["id"]) for r in rows]

        if not req.run_now:
            for mid in msg_ids:
                await _enqueue_job(conn, "sync_excel", {"message_id": mid})
            await conn.commit()
            return {"status": "queued", "queued_count": len(msg_ids), "synced": 0, "failed": 0, "pending": len(msg_ids)}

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
        "processed": len(msg_ids),
        "synced": synced,
        "failed": failed,
        "pending": pending,
        "last_error": last_error,
    }
