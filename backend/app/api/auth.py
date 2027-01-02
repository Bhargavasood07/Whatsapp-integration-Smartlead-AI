import asyncio
import hmac

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.auth import (
    create_access_token,
    hash_password,
    verify_password,
    verify_password_against_hash,
)
from app.config import settings
from app.db import pool
from app.schemas import LoginRequest, LoginResponse
from app.services.sheets import create_new_google_spreadsheet_sync
from app.services.workspaces import (
    ensure_primary_workspace,
    extract_sheet_id,
    get_workspace,
    normalize_email,
    normalize_wa_number,
    primary_owner_email,
    sanitize_workspace_public,
    upsert_workspace,
    workspace_slug,
)

router = APIRouter(prefix="/auth", tags=["auth"])


class RegisterWorkspaceRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=200)
    display_name: str = Field("", max_length=120)
    password: str = Field(..., min_length=4, max_length=200)
    wa_business_number: str = Field("", max_length=32)
    google_sheet_id: str = Field("", max_length=500)
    auto_create_sheet: bool = True


@router.post("/login", response_model=LoginResponse)
async def login(payload: LoginRequest) -> LoginResponse:
    clean_email = normalize_email(payload.email)
    primary = primary_owner_email()

    # Fast path for primary owner env credentials
    if hmac.compare_digest(clean_email, primary) and verify_password(payload.password):
        if pool.is_open:
            async with pool.connection() as conn:
                await ensure_primary_workspace(conn)
        token, expires_at = create_access_token(primary, role="owner")
        return LoginResponse(access_token=token, expires_at=expires_at)

    # Multi-user workspace authentication
    if pool.is_open:
        async with pool.connection() as conn:
            ws = await get_workspace(conn, clean_email)
        if ws and ws.get("is_active", True) and verify_password_against_hash(payload.password, str(ws.get("password_hash") or "")):
            role_val = str(ws.get("role") or "user")
            token, expires_at = create_access_token(clean_email, role=role_val)
            return LoginResponse(access_token=token, expires_at=expires_at)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password",
    )


@router.post("/register")
async def register_user_workspace(payload: RegisterWorkspaceRequest) -> dict:
    """Create a dedicated user account with its own WhatsApp number & new Google Spreadsheet."""
    clean_email = normalize_email(payload.email)
    if not clean_email or "@" not in clean_email:
        raise HTTPException(status_code=400, detail="Valid email address is required.")
    if not pool.is_open:
        raise HTTPException(status_code=503, detail="Database pool is not initialized")

    async with pool.connection() as conn:
        await ensure_primary_workspace(conn)
        existing = await get_workspace(conn, clean_email)
        if existing is not None:
            raise HTTPException(status_code=409, detail="An account with this email already exists.")

        sheet_id = extract_sheet_id(payload.google_sheet_id)
        created_remote = False
        if not sheet_id and payload.auto_create_sheet:
            title = (
                f"SmartLead · {payload.display_name.strip() or clean_email}"
                + (f" ({normalize_wa_number(payload.wa_business_number)})" if payload.wa_business_number.strip() else "")
            )
            try:
                created = await asyncio.to_thread(
                    create_new_google_spreadsheet_sync,
                    title,
                    owner_wa_number=normalize_wa_number(payload.wa_business_number),
                    owner_email=clean_email,
                )
                sheet_id = created["google_sheet_id"]
                created_remote = True
            except Exception:
                pass

        saved = await upsert_workspace(
            conn,
            email=clean_email,
            display_name=payload.display_name.strip() or clean_email.split("@", 1)[0].title(),
            password_hash=hash_password(payload.password),
            role="user",
            wa_business_number=payload.wa_business_number,
            openwa_session_id=f"wa_{workspace_slug(clean_email)[:24]}",
            google_sheet_id=sheet_id,
        )

    token, expires_at = create_access_token(clean_email, role="user")
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires_at,
        "created_remote_sheet": created_remote,
        "workspace": sanitize_workspace_public(saved),
    }
