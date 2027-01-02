"""Per-user workspace APIs (WhatsApp Business Number + dedicated Google Spreadsheet per user)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth import create_access_token, hash_password, require_owner
from app.db import pool
from app.services.sheets import (
    _get_setting_json,
    _set_setting_json,
    build_starter_workbook_bytes,
    create_new_google_spreadsheet_sync,
    sync_google_sheet_bidirectional,
)
from app.services.workspaces import (
    bind_workspace,
    current_workspace_email,
    extract_sheet_id,
    get_workspace,
    list_workspaces,
    normalize_email,
    normalize_wa_number,
    primary_owner_email,
    sanitize_workspace_public,
    scoped_setting_key,
    upsert_workspace,
    workspace_slug,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces", tags=["workspaces"], dependencies=[Depends(require_owner)])


class WorkspaceCreateRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=200)
    display_name: str = Field("", max_length=120)
    password: str = Field(..., min_length=4, max_length=200)
    wa_business_number: str = Field("", max_length=32)
    whatsapp_provider: str = Field("auto", max_length=32)
    openwa_session_id: str = Field("", max_length=120)
    openwa_base_url: str = Field("", max_length=400)
    openwa_api_key: str = Field("", max_length=300)
    google_sheet_id: str = Field("", max_length=500)
    google_sheet_tab: str = Field("WhatsAppLeads", max_length=120)
    google_sheet_messages_tab: str = Field("WhatsAppMessages", max_length=120)
    google_sheet_analytics_tab: str = Field("AnalyticsSummary", max_length=120)
    google_apps_script_url: str = Field("", max_length=500)
    google_apps_script_secret: str = Field("", max_length=200)
    auto_create_sheet: bool = True


class WorkspaceUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    password: str | None = Field(default=None, max_length=200)
    wa_business_number: str | None = Field(default=None, max_length=32)
    whatsapp_provider: str | None = Field(default=None, max_length=32)
    openwa_session_id: str | None = Field(default=None, max_length=120)
    openwa_base_url: str | None = Field(default=None, max_length=400)
    openwa_api_key: str | None = Field(default=None, max_length=300)
    google_sheet_id: str | None = Field(default=None, max_length=500)
    google_sheet_tab: str | None = Field(default=None, max_length=120)
    google_sheet_messages_tab: str | None = Field(default=None, max_length=120)
    google_sheet_analytics_tab: str | None = Field(default=None, max_length=120)
    google_sheet_old_tab: str | None = Field(default=None, max_length=120)
    google_sheet_verification_tab: str | None = Field(default=None, max_length=120)
    google_apps_script_url: str | None = Field(default=None, max_length=500)
    google_apps_script_secret: str | None = Field(default=None, max_length=200)
    google_sheet_auto_sync_enabled: bool | None = None
    google_sheet_sync_interval_seconds: int | None = Field(default=None, ge=5, le=30)
    dashboard_refresh_seconds: int | None = Field(default=None, ge=2, le=30)
    sync_sheet_now: bool = False


class CreateSheetRequest(BaseModel):
    title: str = Field("", max_length=180)
    google_sheet_id: str = Field("", max_length=500)
    lead_tab: str = Field("WhatsAppLeads", max_length=120)
    messages_tab: str = Field("WhatsAppMessages", max_length=120)
    analytics_tab: str = Field("AnalyticsSummary", max_length=120)


def _assert_can_manage(caller: dict[str, Any], target_email: str) -> None:
    caller_email = normalize_email(caller.get("sub") or caller.get("email"))
    caller_role = str(caller.get("role") or "user")
    if caller_role == "owner" or caller_email == normalize_email(target_email) or caller_email == primary_owner_email():
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Only the primary owner or the account owner can modify this user's settings.",
    )


async def _reset_user_sheet_state(conn: Any, email: str) -> None:
    for key in (
        scoped_setting_key("google_sheet_sync_state", email),
        scoped_setting_key("google_sheet_last_snapshot", email),
    ):
        await _set_setting_json(conn, key, {})


@router.get("")
async def get_all_workspaces(caller: dict[str, Any] = Depends(require_owner)) -> dict[str, Any]:
    if not pool.is_open:
        return {"items": [], "active_email": current_workspace_email()}
    async with pool.connection() as conn:
        items = await list_workspaces(conn)
    caller_email = normalize_email(caller.get("sub") or caller.get("email")) or current_workspace_email()
    if str(caller.get("role") or "user") != "owner":
        items = [w for w in items if w["email"] == caller_email]
    return {"items": items, "active_email": current_workspace_email(), "count": len(items)}


@router.get("/current")
async def get_current_workspace() -> dict[str, Any]:
    email = current_workspace_email()
    if not pool.is_open:
        return {"workspace": {"email": email}}
    async with pool.connection() as conn:
        ws = await get_workspace(conn, email)
    if not ws:
        raise HTTPException(status_code=404, detail="Active workspace not found")
    return {"workspace": sanitize_workspace_public(ws)}


@router.put("/current")
async def update_current_workspace(payload: WorkspaceUpdateRequest) -> dict[str, Any]:
    return await update_target_workspace(current_workspace_email(), payload, caller={"sub": current_workspace_email(), "role": "owner"})


@router.post("")
async def create_user_workspace(
    payload: WorkspaceCreateRequest,
    caller: dict[str, Any] = Depends(require_owner),
) -> dict[str, Any]:
    clean_email = normalize_email(payload.email)
    if not clean_email or "@" not in clean_email:
        raise HTTPException(status_code=400, detail="Valid email address is required.")
    if str(caller.get("role") or "user") != "owner" and normalize_email(caller.get("sub")) != primary_owner_email():
        raise HTTPException(status_code=403, detail="Only the primary owner can create additional user workspaces.")
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")

    async with pool.connection() as conn:
        existing = await get_workspace(conn, clean_email)
        if existing is not None:
            raise HTTPException(status_code=409, detail=f"User workspace `{clean_email}` already exists.")

        sheet_id = extract_sheet_id(payload.google_sheet_id)
        created_remote = False
        sheet_note = ""
        if not sheet_id and payload.auto_create_sheet:
            title = (
                f"SmartLead · {payload.display_name.strip() or clean_email}"
                + (f" ({normalize_wa_number(payload.wa_business_number)})" if payload.wa_business_number.strip() else "")
            )
            try:
                created_info = await asyncio.to_thread(
                    create_new_google_spreadsheet_sync,
                    title,
                    lead_tab=payload.google_sheet_tab or "WhatsAppLeads",
                    messages_tab=payload.google_sheet_messages_tab or "WhatsAppMessages",
                    analytics_tab=payload.google_sheet_analytics_tab or "AnalyticsSummary",
                    owner_wa_number=normalize_wa_number(payload.wa_business_number),
                    owner_email=clean_email,
                )
                sheet_id = created_info["google_sheet_id"]
                created_remote = True
                sheet_note = "Created a brand-new live Google Spreadsheet automatically."
            except Exception as exc:
                sheet_note = f"Workspace created with isolated sheet profile ({exc}). Paste your new Google Sheet URL anytime."

        saved = await upsert_workspace(
            conn,
            email=clean_email,
            display_name=payload.display_name.strip() or clean_email.split("@", 1)[0].title(),
            password_hash=hash_password(payload.password),
            role="user",
            wa_business_number=payload.wa_business_number,
            whatsapp_provider=payload.whatsapp_provider or "auto",
            openwa_session_id=payload.openwa_session_id.strip() or f"wa_{workspace_slug(clean_email)[:24]}",
            openwa_base_url=payload.openwa_base_url,
            openwa_api_key=payload.openwa_api_key,
            google_sheet_id=sheet_id,
            google_sheet_tab=payload.google_sheet_tab or "WhatsAppLeads",
            google_sheet_messages_tab=payload.google_sheet_messages_tab or "WhatsAppMessages",
            google_sheet_analytics_tab=payload.google_sheet_analytics_tab or "AnalyticsSummary",
            google_apps_script_url=payload.google_apps_script_url,
            google_apps_script_secret=payload.google_apps_script_secret,
        )

    return {
        "status": "created",
        "created_remote_sheet": created_remote,
        "note": sheet_note or "User workspace created and saved.",
        "workspace": sanitize_workspace_public(saved),
    }


@router.put("/{target_email}")
async def update_target_workspace(
    target_email: str,
    payload: WorkspaceUpdateRequest,
    caller: dict[str, Any] = Depends(require_owner),
) -> dict[str, Any]:
    clean_email = normalize_email(target_email)
    _assert_can_manage(caller, clean_email)
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")

    async with pool.connection() as conn:
        prev = await get_workspace(conn, clean_email)
        if not prev:
            raise HTTPException(status_code=404, detail=f"Workspace `{clean_email}` not found")

        pwd_hash = hash_password(payload.password) if (payload.password and payload.password.strip()) else None
        sheet_changed = payload.google_sheet_id is not None and (
            extract_sheet_id(payload.google_sheet_id) != extract_sheet_id(prev.get("google_sheet_id"))
        )
        saved = await upsert_workspace(
            conn,
            email=clean_email,
            display_name=payload.display_name,
            password_hash=pwd_hash,
            wa_business_number=payload.wa_business_number,
            whatsapp_provider=payload.whatsapp_provider,
            openwa_session_id=payload.openwa_session_id,
            openwa_base_url=payload.openwa_base_url,
            openwa_api_key=payload.openwa_api_key,
            google_sheet_id=payload.google_sheet_id,
            google_sheet_tab=payload.google_sheet_tab,
            google_sheet_messages_tab=payload.google_sheet_messages_tab,
            google_sheet_analytics_tab=payload.google_sheet_analytics_tab,
            google_sheet_old_tab=payload.google_sheet_old_tab,
            google_sheet_verification_tab=payload.google_sheet_verification_tab,
            google_apps_script_url=payload.google_apps_script_url,
            google_apps_script_secret=payload.google_apps_script_secret,
            google_sheet_auto_sync_enabled=payload.google_sheet_auto_sync_enabled,
            google_sheet_sync_interval_seconds=payload.google_sheet_sync_interval_seconds,
            dashboard_refresh_seconds=payload.dashboard_refresh_seconds,
        )
        if sheet_changed:
            await _reset_user_sheet_state(conn, clean_email)
            await conn.commit()

        sync_res: dict[str, Any] = {}
        if payload.sync_sheet_now:
            with bind_workspace(clean_email, saved):
                sync_res = await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=True)

    return {
        "status": "saved",
        "workspace": sanitize_workspace_public(saved),
        "sheet_changed": sheet_changed,
        "sheet_sync": sync_res,
    }


@router.post("/{target_email}/create-sheet")
async def create_new_spreadsheet_for_user(
    target_email: str,
    payload: CreateSheetRequest | None = None,
    caller: dict[str, Any] = Depends(require_owner),
) -> dict[str, Any]:
    """Create or bind a brand-new Google Spreadsheet dedicated to `{target_email}` and save changes."""
    clean_email = normalize_email(target_email)
    _assert_can_manage(caller, clean_email)
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")

    req = payload or CreateSheetRequest()
    async with pool.connection() as conn:
        ws = await get_workspace(conn, clean_email)
        if not ws:
            raise HTTPException(status_code=404, detail=f"Workspace `{clean_email}` not found")

        pasted_id = extract_sheet_id(req.google_sheet_id)
        if pasted_id:
            saved = await upsert_workspace(
                conn,
                email=clean_email,
                google_sheet_id=pasted_id,
                google_sheet_tab=req.lead_tab,
                google_sheet_messages_tab=req.messages_tab,
                google_sheet_analytics_tab=req.analytics_tab,
            )
            await _reset_user_sheet_state(conn, clean_email)
            await conn.commit()
            with bind_workspace(clean_email, saved):
                sync_res = await sync_google_sheet_bidirectional(conn, force_push=True, pull_edits=False)
            return {
                "status": "saved",
                "created_remote": False,
                "workspace": sanitize_workspace_public(saved),
                "sheet_sync": sync_res,
                "message": "Saved new Google Spreadsheet URL for this user.",
            }

        title = req.title.strip() or (
            f"SmartLead · {ws.get('display_name') or clean_email}"
            + (f" ({ws.get('wa_business_number')})" if ws.get("wa_business_number") else "")
        )
        try:
            created = await asyncio.to_thread(
                create_new_google_spreadsheet_sync,
                title,
                lead_tab=req.lead_tab or str(ws.get("google_sheet_tab") or "WhatsAppLeads"),
                messages_tab=req.messages_tab or str(ws.get("google_sheet_messages_tab") or "WhatsAppMessages"),
                analytics_tab=req.analytics_tab or str(ws.get("google_sheet_analytics_tab") or "AnalyticsSummary"),
                owner_wa_number=str(ws.get("wa_business_number") or ""),
                owner_email=clean_email,
            )
            saved = await upsert_workspace(
                conn,
                email=clean_email,
                google_sheet_id=created["google_sheet_id"],
                google_sheet_tab=req.lead_tab,
                google_sheet_messages_tab=req.messages_tab,
                google_sheet_analytics_tab=req.analytics_tab,
            )
            await _reset_user_sheet_state(conn, clean_email)
            await conn.commit()
            return {
                "status": "created_live_google_sheet",
                "created_remote": True,
                "workspace": sanitize_workspace_public(saved),
                "message": f"Created new Google Spreadsheet `{created['google_sheet_id']}` and saved for {clean_email}!",
            }
        except Exception as exc:
            return {
                "status": "needs_new_sheet_url",
                "created_remote": False,
                "workspace": sanitize_workspace_public(ws),
                "starter_xlsx_path": f"/workspaces/{clean_email}/starter-xlsx",
                "sheets_new_url": "https://sheets.new",
                "message": (
                    f"Auto-create requires Google Service Account JSON ({exc}). "
                    "Click 'Open sheets.new' (or download Starter .xlsx and import into Google Sheets), "
                    "paste the new Sheet URL below, and click Save Changes."
                ),
            }


@router.get("/{target_email}/starter-xlsx")
async def download_user_starter_xlsx(
    target_email: str,
    caller: dict[str, Any] = Depends(require_owner),
) -> Response:
    clean_email = normalize_email(target_email)
    _assert_can_manage(caller, clean_email)
    ws: dict[str, Any] = {"email": clean_email}
    if pool.is_open:
        async with pool.connection() as conn:
            found = await get_workspace(conn, clean_email)
            if found:
                ws = found
    content = build_starter_workbook_bytes(
        user_email=clean_email,
        wa_business_number=str(ws.get("wa_business_number") or ""),
        lead_tab=str(ws.get("google_sheet_tab") or "WhatsAppLeads"),
        messages_tab=str(ws.get("google_sheet_messages_tab") or "WhatsAppMessages"),
        analytics_tab=str(ws.get("google_sheet_analytics_tab") or "AnalyticsSummary"),
        old_tab=str(ws.get("google_sheet_old_tab") or "OldSheetSnapshot"),
        verification_tab=str(ws.get("google_sheet_verification_tab") or "VerificationHistory"),
    )
    fname = f"SmartLead-Starter-{workspace_slug(clean_email)}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.post("/{target_email}/switch")
async def switch_active_workspace(
    target_email: str,
    caller: dict[str, Any] = Depends(require_owner),
) -> dict[str, Any]:
    clean_email = normalize_email(target_email)
    _assert_can_manage(caller, clean_email)
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")
    async with pool.connection() as conn:
        ws = await get_workspace(conn, clean_email)
    if not ws:
        raise HTTPException(status_code=404, detail=f"Workspace `{clean_email}` not found")
    role_val = str(ws.get("role") or ("owner" if clean_email == primary_owner_email() else "user"))
    token, expires_at = create_access_token(clean_email, role=role_val)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires_at,
        "workspace": sanitize_workspace_public(ws),
    }
