"""Microsoft Graph Excel Online integration for OneDrive for Business / SharePoint."""

import asyncio
import io
import logging
import time
from typing import Any
from urllib.parse import quote

import httpx
import msal
from openpyxl import Workbook

from app.config import settings

logger = logging.getLogger(__name__)

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
EXCEL_SCOPES = ["Files.ReadWrite"]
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


def _encode_drive_path(file_path: str) -> str:
    clean = (file_path or "WA-SmartLead-Messages.xlsx").strip().lstrip("/")
    return "/".join(quote(part) for part in clean.split("/") if part)


def _table_rows_add_url(file_path: str | None = None, table_name: str | None = None) -> str:
    encoded_path = _encode_drive_path(file_path or settings.ms_excel_file_path)
    tbl = quote((table_name or settings.ms_excel_table_name or "WhatsAppMessages").strip())
    return f"{GRAPH_BASE_URL}/me/drive/root:/{encoded_path}:/workbook/tables/{tbl}/rows/add"


def _workbook_url(file_path: str | None = None) -> str:
    encoded_path = _encode_drive_path(file_path or settings.ms_excel_file_path)
    return f"{GRAPH_BASE_URL}/me/drive/root:/{encoded_path}:"


def build_initial_workbook_bytes() -> bytes:
    """Create a valid `.xlsx` workbook containing the 9 header columns for `WhatsAppMessages`."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Messages"
    ws.append(list(EXCEL_COLUMNS))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class ExcelOnlineService:
    """Handles Microsoft Entra OAuth2 + Microsoft Graph Excel table append operations."""

    def __init__(self) -> None:
        self._cached_access_token: str = ""
        self._cached_expires_at: float = 0.0

    def is_oauth_app_configured(self) -> bool:
        return bool(settings.ms_client_id.strip())

    def is_connected(self) -> bool:
        return bool(settings.ms_client_id.strip() and settings.ms_refresh_token.strip())

    def _authority(self) -> str:
        tenant = (settings.ms_tenant_id or "organizations").strip() or "organizations"
        return f"https://login.microsoftonline.com/{tenant}"

    def _msal_app(self) -> msal.ClientApplication:
        if not settings.ms_client_id.strip():
            raise ExcelSyncError("MS_CLIENT_ID is not configured.")
        if settings.ms_client_secret.strip():
            return msal.ConfidentialClientApplication(
                client_id=settings.ms_client_id.strip(),
                client_credential=settings.ms_client_secret.strip(),
                authority=self._authority(),
            )
        return msal.PublicClientApplication(
            client_id=settings.ms_client_id.strip(),
            authority=self._authority(),
        )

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
        is_personal_account = tid == PERSONAL_MSA_TENANT_ID
        return {
            "refresh_token": refresh_token,
            "access_token": access_token,
            "expires_in": expires_in,
            "account_email": claims.get("preferred_username") or claims.get("email") or "",
            "tenant_id": tid,
            "is_personal_account": is_personal_account,
        }

    async def get_access_token(self, force_refresh: bool = False) -> str:
        if (
            not force_refresh
            and self._cached_access_token
            and time.time() < self._cached_expires_at
        ):
            return self._cached_access_token

        if not settings.ms_refresh_token.strip():
            raise ExcelSyncError("MS_REFRESH_TOKEN is not configured. Authorize Microsoft 365 first.")

        app = self._msal_app()
        result: dict[str, Any] = await asyncio.to_thread(
            app.acquire_token_by_refresh_token,
            settings.ms_refresh_token.strip(),
            scopes=EXCEL_SCOPES,
        )
        if "error" in result or not result.get("access_token"):
            desc = result.get("error_description") or result.get("error") or "Unknown token refresh failure"
            raise ExcelSyncError(f"Microsoft OAuth token refresh failed: {desc}")

        self._cached_access_token = str(result["access_token"])
        self._cached_expires_at = time.time() + max(60, int(result.get("expires_in") or 3600) - 60)
        rotated = str(result.get("refresh_token") or "")
        if rotated and rotated != settings.ms_refresh_token:
            from app.services.env_sync import persist_env_updates

            persist_env_updates({"MS_REFRESH_TOKEN": rotated})
        return self._cached_access_token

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
                    if "MSA" in txt or "personal" in txt.lower() or "BadRequest" in txt and "/workbook" in url:
                        raise ExcelPersonalAccountError(
                            f"Microsoft Graph Excel API error (HTTP {resp.status_code}): {txt}. "
                            "Note: Excel Workbook REST APIs require OneDrive for Business / Microsoft 365 Work or School."
                        )
                    raise ExcelSyncError(f"Microsoft Graph HTTP {resp.status_code}: {txt}")
                return resp.json() if resp.content else {"status": "ok"}

        raise ExcelSyncError(last_err or "Microsoft Graph request exhausted retries.")

    async def ensure_workbook_and_table(self) -> dict[str, Any]:
        """Verify or create `WA-SmartLead-Messages.xlsx` + formatted `WhatsAppMessages` table."""
        table_name = (settings.ms_excel_table_name or "WhatsAppMessages").strip()
        wb_base = _workbook_url()
        tbl_url = f"{wb_base}/workbook/tables/{quote(table_name)}"
        try:
            existing = await self._graph_request("GET", tbl_url)
            return {"status": "ready", "created": False, "table": existing}
        except ExcelSyncError as exc:
            if "404" not in str(exc) and "itemNotFound" not in str(exc):
                raise

        # Upload starter workbook if workbook/table missing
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
