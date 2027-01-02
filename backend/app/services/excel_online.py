"""Microsoft Graph Excel Online integration for OneDrive for Business / SharePoint.

Supports both:
1. Public-client Device Code OAuth2 (`EXCEL_CLIENT_ID`, `EXCEL_TENANT_ID`, `EXCEL_TOKEN_ENCRYPTION_KEY`)
   with Fernet-encrypted refresh token persistence in `excel_oauth_tokens`.
2. Optional Confidential/Redirect Web OAuth2 (`MS_CLIENT_SECRET`, `MS_REDIRECT_URI`).
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings
from app.db import pool

logger = logging.getLogger(__name__)

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
EXCEL_SCOPES = ["Files.ReadWrite"]
DEVICE_CODE_SCOPE = "offline_access Files.ReadWrite User.Read"
PERSONAL_MSA_TENANT_ID = "9188040d-6c67-4c5b-b112-36a304b66dad"

EXCEL_COLUMNS: tuple[str, ...] = (
    "Message ID",
    "Customer Name",
    "Phone Number",
    "Message",
    "Message Type",
    "Direction",
    "Received At",
    "Lead Score",
    "Excel Sync Status",
)


class ExcelSyncError(RuntimeError):
    """Raised when Microsoft Graph / Excel Online rejects or fails an operation."""


class ExcelPersonalAccountError(ExcelSyncError):
    """Raised when a consumer/personal OneDrive account is used instead of Work/School."""


def generate_fernet_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode("utf-8")


def _get_fernet() -> Any:
    from cryptography.fernet import Fernet

    key = settings.excel_token_encryption_key.strip()
    if not key:
        raise ExcelSyncError(
            "EXCEL_TOKEN_ENCRYPTION_KEY is not configured. Generate one with Fernet.generate_key()."
        )
    return Fernet(key.encode("utf-8"))


def _encode_drive_path(file_path: str) -> str:
    clean = (file_path or settings.effective_excel_workbook_path or "WA-SmartLead-Messages.xlsx").strip().lstrip("/")
    return "/".join(quote(part) for part in clean.split("/") if part)


def _table_rows_add_url(file_path: str | None = None, table_name: str | None = None) -> str:
    encoded_path = _encode_drive_path(file_path or settings.effective_excel_workbook_path)
    tbl = quote((table_name or settings.effective_excel_table_name or "WhatsAppMessages").strip())
    return f"{GRAPH_BASE_URL}/me/drive/root:/{encoded_path}:/workbook/tables/{tbl}/rows/add"


def _workbook_url(file_path: str | None = None) -> str:
    encoded_path = _encode_drive_path(file_path or settings.effective_excel_workbook_path)
    return f"{GRAPH_BASE_URL}/me/drive/root:/{encoded_path}:"


def build_initial_workbook_bytes() -> bytes:
    """Create a starter `.xlsx` workbook containing the 9 header columns for `WhatsAppMessages`."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Messages"
    ws.append(list(EXCEL_COLUMNS))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class ExcelOnlineService:
    """Handles Microsoft Entra OAuth2 + encrypted token store + Graph Excel table append operations."""

    def __init__(self) -> None:
        self._cached_access_token: str = ""
        self._cached_expires_at: float = 0.0

    def is_oauth_app_configured(self) -> bool:
        return bool(settings.effective_excel_client_id)

    def has_encryption_key(self) -> bool:
        return bool(settings.excel_token_encryption_key.strip())

    def is_connected(self) -> bool:
        """Fast synchronous readiness indicator based on env or cached token (async check uses DB too)."""
        return bool(
            self.is_oauth_app_configured()
            and (settings.ms_refresh_token.strip() or self._cached_access_token)
        )

    async def is_connected_db(self) -> dict[str, Any]:
        """Authoritative async status checking `excel_oauth_tokens` + `ms_refresh_token` fallback."""
        db_row: dict[str, Any] | None = None
        if pool.is_open:
            try:
                async with pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT connected_at, account_email, tenant_id FROM excel_oauth_tokens WHERE id = 1"
                        )
                        db_row = await cur.fetchone()
            except Exception as exc:
                logger.debug("excel_oauth_tokens check skipped: %s", type(exc).__name__)

        connected = bool(
            self.is_oauth_app_configured()
            and (db_row or settings.ms_refresh_token.strip())
        )
        return {
            "connected": connected,
            "connected_at": db_row.get("connected_at") if db_row else None,
            "account_email": (db_row or {}).get("account_email") or "",
            "tenant_id": (db_row or {}).get("tenant_id") or settings.effective_excel_tenant_id,
        }

    def _authority(self) -> str:
        tenant = settings.effective_excel_tenant_id or "organizations"
        return f"https://login.microsoftonline.com/{quote(tenant, safe='')}"

    def _token_endpoint(self) -> str:
        return f"{self._authority()}/oauth2/v2.0/token"

    def _msal_app(self) -> Any:
        import msal

        client_id = settings.effective_excel_client_id
        if not client_id:
            raise ExcelSyncError("EXCEL_CLIENT_ID is not configured.")
        if settings.ms_client_secret.strip():
            return msal.ConfidentialClientApplication(
                client_id=client_id,
                client_credential=settings.ms_client_secret.strip(),
                authority=self._authority(),
            )
        return msal.PublicClientApplication(
            client_id=client_id,
            authority=self._authority(),
        )

    async def save_refresh_token(
        self,
        refresh_token: str,
        *,
        account_email: str = "",
        tenant_id: str = "",
    ) -> None:
        """Persist Fernet-encrypted refresh token in `excel_oauth_tokens`, or fallback env if no key."""
        if not refresh_token:
            return
        if self.has_encryption_key() and pool.is_open:
            encrypted = _get_fernet().encrypt(refresh_token.encode("utf-8")).decode("utf-8")
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO excel_oauth_tokens (
                            id, refresh_token_ciphertext, account_email, tenant_id, connected_at, updated_at
                        )
                        VALUES (1, %s, %s, %s, NOW(), NOW())
                        ON CONFLICT (id) DO UPDATE SET
                            refresh_token_ciphertext = EXCLUDED.refresh_token_ciphertext,
                            account_email = COALESCE(NULLIF(EXCLUDED.account_email, ''), excel_oauth_tokens.account_email),
                            tenant_id = COALESCE(NULLIF(EXCLUDED.tenant_id, ''), excel_oauth_tokens.tenant_id),
                            connected_at = NOW(),
                            updated_at = NOW()
                        """,
                        (encrypted, account_email or None, tenant_id or None),
                    )
                await conn.commit()
        elif settings.ms_refresh_token != refresh_token:
            from app.services.env_sync import persist_env_updates

            persist_env_updates({"MS_REFRESH_TOKEN": refresh_token})

    async def load_refresh_token(self) -> str:
        """Load decrypted refresh token from `excel_oauth_tokens` or fallback `MS_REFRESH_TOKEN`."""
        if pool.is_open and self.has_encryption_key():
            try:
                async with pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT refresh_token_ciphertext FROM excel_oauth_tokens WHERE id = 1"
                        )
                        row = await cur.fetchone()
                if row and row.get("refresh_token_ciphertext"):
                    return _get_fernet().decrypt(
                        str(row["refresh_token_ciphertext"]).encode("utf-8")
                    ).decode("utf-8")
            except Exception as exc:
                raise ExcelSyncError(f"Could not decrypt stored Microsoft refresh token: {exc}") from exc

        if settings.ms_refresh_token.strip():
            return settings.ms_refresh_token.strip()
        raise ExcelSyncError("Microsoft Excel Online is not connected. Complete Microsoft sign-in first.")

    async def start_device_login(self) -> dict[str, Any]:
        """Initiate OAuth2 Device Code Flow (`offline_access Files.ReadWrite User.Read`)."""
        client_id = settings.effective_excel_client_id
        if not client_id:
            raise ExcelSyncError("Set EXCEL_CLIENT_ID from your Microsoft Entra app registration first.")
        url = f"{self._authority()}/oauth2/v2.0/devicecode"
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                url,
                data={"client_id": client_id, "scope": DEVICE_CODE_SCOPE},
            )
            if resp.status_code >= 400:
                raise ExcelSyncError(f"Microsoft device-code start failed ({resp.status_code}): {resp.text[:300]}")
            return resp.json()

    async def complete_device_login(self, device_code: str) -> dict[str, Any]:
        """Poll Microsoft token endpoint for the device code and store Fernet-encrypted refresh token."""
        client_id = settings.effective_excel_client_id
        if not client_id:
            raise ExcelSyncError("EXCEL_CLIENT_ID is not configured.")
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                self._token_endpoint(),
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": client_id,
                    "device_code": device_code,
                },
            )
        payload = resp.json()
        if resp.status_code >= 400:
            err = payload.get("error")
            if err == "authorization_pending":
                return {"status": "pending", "message": "Approve the sign-in request on Microsoft, then check again."}
            if err == "slow_down":
                return {"status": "pending", "message": "Microsoft asks to wait a few seconds before checking again."}
            raise ExcelSyncError(payload.get("error_description") or payload.get("error") or "Microsoft sign-in failed.")

        refresh_token = str(payload.get("refresh_token") or "")
        access_token = str(payload.get("access_token") or "")
        if not refresh_token:
            raise ExcelSyncError("Microsoft did not return a refresh token. Ensure offline_access scope is allowed.")

        if access_token:
            self._cached_access_token = access_token
            self._cached_expires_at = time.time() + max(60, int(payload.get("expires_in") or 3600) - 60)

        profile = await self._fetch_user_profile(access_token) if access_token else {}
        acct_email = profile.get("userPrincipalName") or profile.get("mail") or ""
        await self.save_refresh_token(
            refresh_token,
            account_email=acct_email,
            tenant_id=settings.effective_excel_tenant_id,
        )
        return {
            "status": "connected",
            "message": "Microsoft Excel Online connected.",
            "account_email": acct_email,
        }

    async def _fetch_user_profile(self, access_token: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.get(f"{GRAPH_BASE_URL}/me", headers={"Authorization": f"Bearer {access_token}"})
                if r.status_code == 200:
                    return r.json()
        except Exception:
            pass
        return {}

    def build_auth_url(self, state: str = "smartlead_excel") -> str:
        app = self._msal_app()
        return app.get_authorization_request_url(
            scopes=EXCEL_SCOPES,
            state=state,
            redirect_uri=settings.ms_redirect_uri.strip(),
            prompt="select_account",
        )

    async def exchange_code_for_tokens(self, code: str) -> dict[str, Any]:
        """Exchange authorization code cleanly via MSAL and warn if consumer/personal OneDrive."""
        app = self._msal_app()
        result: dict[str, Any] = await asyncio.to_thread(
            app.acquire_token_by_authorization_code,
            code,
            scopes=EXCEL_SCOPES,
            redirect_uri=settings.ms_redirect_uri.strip(),
        )
        if "error" in result:
            desc = result.get("error_description") or result.get("error")
            raise ExcelSyncError(f"Microsoft OAuth exchange failed: {desc}")

        refresh_token = str(result.get("refresh_token") or "")
        access_token = str(result.get("access_token") or "")
        expires_in = int(result.get("expires_in") or 3600)
        if access_token:
            self._cached_access_token = access_token
            self._cached_expires_at = time.time() + max(60, expires_in - 60)

        claims = result.get("id_token_claims") or {}
        tid = str(claims.get("tid") or "")
        email = str(claims.get("preferred_username") or claims.get("email") or "")
        is_personal_account = tid == PERSONAL_MSA_TENANT_ID
        if refresh_token:
            await self.save_refresh_token(refresh_token, account_email=email, tenant_id=tid)

        return {
            "refresh_token": refresh_token,
            "access_token": access_token,
            "expires_in": expires_in,
            "account_email": email,
            "tenant_id": tid,
            "is_personal_account": is_personal_account,
        }

    async def get_access_token(self, force_refresh: bool = False) -> str:
        if not force_refresh and self._cached_access_token and time.time() < self._cached_expires_at:
            return self._cached_access_token

        refresh_token = await self.load_refresh_token()
        client_id = settings.effective_excel_client_id
        token_data: dict[str, str] = {
            "client_id": client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": DEVICE_CODE_SCOPE,
        }
        if settings.ms_client_secret.strip():
            token_data["client_secret"] = settings.ms_client_secret.strip()

        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(self._token_endpoint(), data=token_data)
            if resp.status_code >= 400:
                raise ExcelSyncError(f"Microsoft OAuth token refresh failed ({resp.status_code}): {resp.text[:300]}")
            result = resp.json()

        access_token = str(result.get("access_token") or "")
        if not access_token:
            raise ExcelSyncError("Microsoft token refresh did not return an access_token.")

        self._cached_access_token = access_token
        self._cached_expires_at = time.time() + max(60, int(result.get("expires_in") or 3600) - 60)
        rotated = str(result.get("refresh_token") or "")
        if rotated and rotated != refresh_token:
            await self.save_refresh_token(rotated)
        return access_token

    async def _graph_request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        content_bytes: bytes | None = None,
        content_type: str = "application/json",
    ) -> dict[str, Any]:
        token = await self.get_access_token()
        headers = {"Authorization": f"Bearer {token}"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        elif content_bytes is not None:
            headers["Content-Type"] = content_type

        last_err: str = ""
        async with httpx.AsyncClient(timeout=25.0) as client:
            for attempt in range(1, 4):
                resp = await client.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    content=content_bytes,
                )
                if resp.status_code == 401 and attempt == 1:
                    token = await self.get_access_token(force_refresh=True)
                    headers["Authorization"] = f"Bearer {token}"
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    last_err = f"Microsoft Graph HTTP {resp.status_code}: {resp.text[:240]}"
                    retry_after = int(resp.headers.get("Retry-After", str(2 ** attempt)))
                    await asyncio.sleep(min(retry_after, 10))
                    continue
                if resp.status_code >= 400:
                    txt = resp.text[:400]
                    if "MSA" in txt or "personal" in txt.lower() or ("BadRequest" in txt and "/workbook" in url):
                        raise ExcelPersonalAccountError(
                            f"Microsoft Graph Excel API error (HTTP {resp.status_code}): {txt}. "
                            "Note: Excel Workbook REST APIs require OneDrive for Business / Microsoft 365 Work or School."
                        )
                    raise ExcelSyncError(f"Microsoft Graph HTTP {resp.status_code}: {txt}")
                return resp.json() if resp.content else {"status": "ok"}

        raise ExcelSyncError(last_err or "Microsoft Graph request exhausted retries.")

    async def ensure_workbook_and_table(self) -> dict[str, Any]:
        """Verify or create `WA-SmartLead-Messages.xlsx` + formatted `WhatsAppMessages` table."""
        table_name = settings.effective_excel_table_name or "WhatsAppMessages"
        wb_base = _workbook_url()
        tbl_url = f"{wb_base}/workbook/tables/{quote(table_name)}"
        try:
            existing = await self._graph_request("GET", tbl_url)
            return {"status": "ready", "created": False, "table": existing}
        except ExcelSyncError as exc:
            if "404" not in str(exc) and "itemNotFound" not in str(exc):
                raise

        try:
            await self._graph_request(
                "PUT",
                f"{wb_base}/content",
                content_bytes=build_initial_workbook_bytes(),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        except ExcelSyncError:
            pass

        created_tbl = await self._graph_request(
            "POST",
            f"{wb_base}/workbook/tables/add",
            json_body={"address": "A1:I1", "hasHeaders": True},
        )
        tbl_id = str(created_tbl.get("id") or created_tbl.get("name") or "")
        if tbl_id and created_tbl.get("name") != table_name:
            created_tbl = await self._graph_request(
                "PATCH",
                f"{wb_base}/workbook/tables/{quote(tbl_id)}",
                json_body={"name": table_name},
            )
        return {"status": "provisioned", "created": True, "table": created_tbl}

    async def append_message_row(
        self,
        *,
        message_id: str,
        customer_name: str,
        phone_number: str,
        message_body: str,
        message_type: str,
        direction: str,
        received_at: str,
        lead_score: str,
    ) -> dict[str, Any]:
        """Append 1 message row to the `WhatsAppMessages` Excel table (never overwrites)."""
        url = _table_rows_add_url()
        payload = {
            "index": None,
            "values": [
                [
                    str(message_id),
                    str(customer_name or "WhatsApp Customer"),
                    str(phone_number),
                    str(message_body or ""),
                    str(message_type or "text"),
                    str(direction or "inbound"),
                    str(received_at),
                    str(lead_score or "Cold"),
                    "Synced",
                ]
            ],
        }
        res = await self._graph_request("POST", url, json_body=payload)
        return {
            "status": "synced",
            "index": res.get("index"),
            "response": res,
        }


excel_online_service = ExcelOnlineService()
