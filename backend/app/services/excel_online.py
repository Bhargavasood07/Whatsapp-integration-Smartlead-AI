"""Microsoft Graph Excel Online integration for new WhatsApp messages."""
import logging
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from cryptography.fernet import Fernet

from app.config import settings
from app.db import pool

logger = logging.getLogger(__name__)
GRAPH = "https://graph.microsoft.com/v1.0"


def _fernet() -> Fernet:
    if not settings.excel_token_encryption_key:
        raise RuntimeError("EXCEL_TOKEN_ENCRYPTION_KEY is not configured")
    return Fernet(settings.excel_token_encryption_key.encode())


async def _stored_refresh_token() -> str:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT refresh_token_ciphertext FROM excel_oauth_tokens WHERE id = 1")
            row = await cur.fetchone()
    if not row:
        raise RuntimeError("Excel Online is not connected. Complete Microsoft device sign-in first.")
    return _fernet().decrypt(row["refresh_token_ciphertext"].encode()).decode()


async def _save_refresh_token(refresh_token: str) -> None:
    encrypted = _fernet().encrypt(refresh_token.encode()).decode()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO excel_oauth_tokens (id, refresh_token_ciphertext, connected_at)
                   VALUES (1, %s, NOW())
                   ON CONFLICT (id) DO UPDATE SET
                     refresh_token_ciphertext = EXCLUDED.refresh_token_ciphertext,
                     connected_at = NOW(), updated_at = NOW()""",
                (encrypted,),
            )
        await conn.commit()


async def _access_token() -> str:
    refresh_token = await _stored_refresh_token()
    tenant = quote(settings.excel_tenant_id, safe="")
    url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.post(url, data={
            "client_id": settings.excel_client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": "offline_access Files.ReadWrite User.Read",
        })
        response.raise_for_status()
        payload = response.json()
    if payload.get("refresh_token"):
        await _save_refresh_token(payload["refresh_token"])
    return payload["access_token"]


async def start_device_login() -> dict:
    if not settings.excel_client_id:
        raise RuntimeError("Set EXCEL_CLIENT_ID from your Microsoft Entra app registration.")
    tenant = quote(settings.excel_tenant_id, safe="")
    url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/devicecode"
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.post(url, data={
            "client_id": settings.excel_client_id,
            "scope": "offline_access Files.ReadWrite User.Read",
        })
        response.raise_for_status()
        return response.json()


async def complete_device_login(device_code: str) -> dict:
    tenant = quote(settings.excel_tenant_id, safe="")
    url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.post(url, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": settings.excel_client_id,
            "device_code": device_code,
        })
    payload = response.json()
    if response.status_code >= 400:
        error = payload.get("error")
        if error == "authorization_pending":
            return {"status": "pending", "message": "Approve the sign-in request, then check again."}
        if error == "slow_down":
            return {"status": "pending", "message": "Microsoft asks you to wait a little longer before checking again."}
        raise RuntimeError(payload.get("error_description", "Microsoft sign-in failed."))
    refresh_token = payload.get("refresh_token")
    if not refresh_token:
        raise RuntimeError("Microsoft did not return a refresh token. Ensure offline_access is included.")
    await _save_refresh_token(refresh_token)
    return {"status": "connected", "message": "Microsoft Excel Online connected."}


async def excel_connection_status() -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT connected_at FROM excel_oauth_tokens WHERE id = 1")
            row = await cur.fetchone()
    return {"connected": bool(row), "connected_at": row["connected_at"] if row else None,
            "workbook": settings.excel_workbook_path, "table": settings.excel_table_name}


async def append_message(message_id: str) -> None:
    """Append one newly persisted inbound message; retries remain in the PostgreSQL outbox."""
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """SELECT m.id, m.wamid, m.direction, m.body, m.raw_type, m.sent_at,
                          c.name, c.phone, COALESCE(l.score, 'New') AS lead_score
                   FROM messages m JOIN contacts c ON c.id = m.contact_id
                   LEFT JOIN leads l ON l.contact_id = c.id
                   WHERE m.id = %s""", (message_id,))
            row = await cur.fetchone()
            if not row:
                logger.warning("Excel sync skipped: message %s no longer exists", message_id)
                return
            await cur.execute("SELECT status FROM excel_message_sync WHERE message_id = %s", (message_id,))
            sync_row = await cur.fetchone()
            if sync_row and sync_row["status"] == "synced":
                return

    try:
        token = await _access_token()
        workbook_path = quote(settings.excel_workbook_path.lstrip("/"), safe="/")
        table = quote(settings.excel_table_name, safe="")
        url = f"{GRAPH}/me/drive/root:/{workbook_path}:/workbook/tables/{table}/rows/add"
        values = [[
            str(row["wamid"] or row["id"]), str(row["name"] or ""), str(row["phone"] or ""),
            str(row["body"] or ""), str(row["raw_type"] or "text"), str(row["direction"]),
            row["sent_at"].astimezone(timezone.utc).isoformat() if row["sent_at"].tzinfo else row["sent_at"].replace(tzinfo=timezone.utc).isoformat(),
            str(row["lead_score"]), "Synced",
        ]]
        async with httpx.AsyncClient(timeout=35) as client:
            response = await client.post(url, headers={"Authorization": f"Bearer {token}",
                "Content-Type": "application/json"}, json={"index": None, "values": values})
            response.raise_for_status()
    except Exception as exc:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """INSERT INTO excel_message_sync (message_id, status, last_error)
                       VALUES (%s, 'failed', %s)
                       ON CONFLICT (message_id) DO UPDATE SET status='failed',
                         last_error=EXCLUDED.last_error, updated_at=NOW()""",
                    (message_id, str(exc)[:1000]),
                )
            await conn.commit()
        raise

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO excel_message_sync (message_id, status, synced_at, last_error)
                   VALUES (%s, 'synced', NOW(), NULL)
                   ON CONFLICT (message_id) DO UPDATE SET status='synced', synced_at=NOW(),
                     last_error=NULL, updated_at=NOW()""", (message_id,))
        await conn.commit()
