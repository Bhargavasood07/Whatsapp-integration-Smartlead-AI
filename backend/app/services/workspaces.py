"""Per-user workspace isolation (WhatsApp Business Number + dedicated Google Spreadsheet per user)."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import re
from pathlib import Path
from typing import Any, Iterator

from app.config import settings

_WS_EMAIL_CTX: ContextVar[str] = ContextVar("smartlead_ws_email", default="")
_WS_ROW_CTX: ContextVar[dict[str, Any] | None] = ContextVar("smartlead_ws_row", default=None)


def normalize_email(email: str | None) -> str:
    return str(email or "").strip().lower()


def primary_owner_email() -> str:
    return normalize_email(settings.owner_email) or "owner@omission.in"


def normalize_wa_number(raw: str | None) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    digits = "".join(ch for ch in val if ch.isdigit())
    if len(digits) >= 7:
        return f"+{digits}"
    return val


def extract_sheet_id(raw: str | None) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", txt)
    if m:
        return m.group(1)
    return txt


def sheet_url_for_id(sheet_id: str | None) -> str:
    clean = extract_sheet_id(sheet_id)
    return f"https://docs.google.com/spreadsheets/d/{clean}/edit?gid=0#gid=0" if clean else ""


def current_workspace_email() -> str:
    return normalize_email(_WS_EMAIL_CTX.get()) or primary_owner_email()


def current_workspace_row() -> dict[str, Any] | None:
    return _WS_ROW_CTX.get()


def is_primary_workspace(email: str | None = None) -> bool:
    target = normalize_email(email) or current_workspace_email()
    return target == primary_owner_email()


def workspace_slug(email: str | None = None) -> str:
    clean = normalize_email(email) or current_workspace_email()
    slug = re.sub(r"[^a-z0-9]+", "_", clean).strip("_")
    return slug or "owner"


def scoped_setting_key(base_key: str, email: str | None = None) -> str:
    if is_primary_workspace(email):
        return base_key
    target = normalize_email(email) or current_workspace_email()
    return f"{base_key}::{target}"


def workspace_snapshot_dir(base_dir: Path, email: str | None = None) -> Path:
    if is_primary_workspace(email):
        return base_dir
    return base_dir / "users" / workspace_slug(email)


@contextmanager
def bind_workspace(email: str | None, row: dict[str, Any] | None = None) -> Iterator[None]:
    t_email = _WS_EMAIL_CTX.set(normalize_email(email))
    t_row = _WS_ROW_CTX.set(row)
    try:
        yield
    finally:
        _WS_ROW_CTX.reset(t_row)
        _WS_EMAIL_CTX.reset(t_email)


def workspace_setting(attr: str, default: Any = "") -> Any:
    """Resolve per-user setting from bound workspace row, falling back to global Settings for primary owner."""
    ws = _WS_ROW_CTX.get()
    if isinstance(ws, dict) and attr in ws:
        val = ws[attr]
        if attr in (
            "google_sheet_id",
            "google_sheet_url",
            "wa_business_number",
            "openwa_session_id",
            "google_apps_script_url",
            "google_apps_script_secret",
        ):
            if val is not None and str(val).strip():
                return str(val).strip()
            if not is_primary_workspace(ws.get("email")):
                return ""
        elif val is not None and str(val).strip() != "":
            return val
    return getattr(settings, attr, default)


def sanitize_workspace_public(ws: dict[str, Any]) -> dict[str, Any]:
    """Return user workspace metadata without exposing secrets or password hashes."""
    sheet_id = extract_sheet_id(ws.get("google_sheet_id"))
    sheet_url = str(ws.get("google_sheet_url") or "").strip() or sheet_url_for_id(sheet_id)
    return {
        "email": normalize_email(ws.get("email")),
        "display_name": str(ws.get("display_name") or ""),
        "role": str(ws.get("role") or "user"),
        "wa_business_number": str(ws.get("wa_business_number") or ""),
        "whatsapp_provider": str(ws.get("whatsapp_provider") or "auto"),
        "openwa_session_id": str(ws.get("openwa_session_id") or ""),
        "openwa_base_url": str(ws.get("openwa_base_url") or ""),
        "openwa_api_key_set": bool(str(ws.get("openwa_api_key") or "").strip() or (is_primary_workspace(ws.get("email")) and settings.openwa_api_key.strip())),
        "google_sheet_id": sheet_id,
        "google_sheet_url": sheet_url,
        "google_sheet_tab": str(ws.get("google_sheet_tab") or "WhatsAppLeads"),
        "google_sheet_messages_tab": str(ws.get("google_sheet_messages_tab") or "WhatsAppMessages"),
        "google_sheet_analytics_tab": str(ws.get("google_sheet_analytics_tab") or "AnalyticsSummary"),
        "google_sheet_old_tab": str(ws.get("google_sheet_old_tab") or "OldSheetSnapshot"),
        "google_sheet_verification_tab": str(ws.get("google_sheet_verification_tab") or "VerificationHistory"),
        "google_apps_script_url": str(ws.get("google_apps_script_url") or ""),
        "google_apps_script_secret_set": bool(str(ws.get("google_apps_script_secret") or "").strip()),
        "google_sheet_auto_sync_enabled": bool(ws.get("google_sheet_auto_sync_enabled", True)),
        "google_sheet_sync_interval_seconds": int(ws.get("google_sheet_sync_interval_seconds") or 15),
        "dashboard_refresh_seconds": int(ws.get("dashboard_refresh_seconds") or 2),
        "is_active": bool(ws.get("is_active", True)),
        "is_primary_owner": is_primary_workspace(ws.get("email")),
        "created_at": str(ws.get("created_at") or ""),
        "updated_at": str(ws.get("updated_at") or ""),
    }


async def ensure_primary_workspace(conn: Any) -> dict[str, Any]:
    """Ensure the primary owner workspace row exists, inheriting defaults on initial seed only."""
    owner = primary_owner_email()
    sheet_id = extract_sheet_id(settings.google_sheet_id)
    async with conn.cursor() as cur:
        await cur.execute("SELECT * FROM user_workspaces WHERE email = %s", (owner,))
        existing = await cur.fetchone()
        if existing:
            return existing

        await cur.execute(
            """
            INSERT INTO user_workspaces (
                email, display_name, password_hash, role,
                wa_business_number, whatsapp_provider,
                openwa_session_id, openwa_base_url, openwa_api_key,
                google_sheet_id, google_sheet_url,
                google_sheet_tab, google_sheet_messages_tab, google_sheet_analytics_tab,
                google_sheet_old_tab, google_sheet_verification_tab,
                google_apps_script_url, google_apps_script_secret,
                google_sheet_auto_sync_enabled, google_sheet_sync_interval_seconds, dashboard_refresh_seconds
            )
            VALUES (
                %s, %s, %s, 'owner',
                %s, %s,
                %s, %s, %s,
                %s, %s,
                %s, %s, %s,
                %s, %s,
                %s, %s,
                %s, %s, %s
            )
            ON CONFLICT (email) DO NOTHING
            """,
            (
                owner,
                "Primary Owner",
                settings.owner_password_hash or "",
                normalize_wa_number(settings.wa_business_number),
                settings.whatsapp_provider or "auto",
                settings.openwa_session_id or "",
                settings.openwa_base_url or "",
                "",  # Keep global .env secret out of DB unless explicitly overridden
                sheet_id,
                sheet_url_for_id(sheet_id),
                settings.google_sheet_tab or "WhatsAppLeads",
                settings.google_sheet_messages_tab or "WhatsAppMessages",
                settings.google_sheet_analytics_tab or "AnalyticsSummary",
                settings.google_sheet_old_tab or "OldSheetSnapshot",
                settings.google_sheet_verification_tab or "VerificationHistory",
                settings.google_apps_script_url or "",
                settings.google_apps_script_secret or "",
                bool(settings.google_sheet_auto_sync_enabled),
                int(settings.effective_sheet_sync_interval),
                int(settings.effective_dashboard_refresh_seconds),
            ),
        )
        await conn.commit()
        await cur.execute("SELECT * FROM user_workspaces WHERE email = %s", (owner,))
        return await cur.fetchone() or {"email": owner, "role": "owner"}


async def get_workspace(conn: Any, email: str | None) -> dict[str, Any] | None:
    clean = normalize_email(email)
    if not clean:
        return None
    if clean == primary_owner_email():
        return await ensure_primary_workspace(conn)
    async with conn.cursor() as cur:
        await cur.execute("SELECT * FROM user_workspaces WHERE email = %s", (clean,))
        return await cur.fetchone()


async def list_workspaces(conn: Any) -> list[dict[str, Any]]:
    await ensure_primary_workspace(conn)
    async with conn.cursor() as cur:
        await cur.execute("SELECT * FROM user_workspaces ORDER BY CASE WHEN role = 'owner' THEN 0 ELSE 1 END, email ASC")
        rows = await cur.fetchall()
    return [sanitize_workspace_public(r) for r in rows]


async def list_workspace_rows(conn: Any) -> list[dict[str, Any]]:
    """Return raw user_workspaces rows (for internal worker/sync dispatch)."""
    await ensure_primary_workspace(conn)
    async with conn.cursor() as cur:
        await cur.execute("SELECT * FROM user_workspaces WHERE COALESCE(is_active, TRUE) = TRUE ORDER BY CASE WHEN role = 'owner' THEN 0 ELSE 1 END, email ASC")
        return list(await cur.fetchall())


async def upsert_workspace(
    conn: Any,
    *,
    email: str,
    display_name: str | None = None,
    password_hash: str | None = None,
    role: str | None = None,
    wa_business_number: str | None = None,
    whatsapp_provider: str | None = None,
    openwa_session_id: str | None = None,
    openwa_base_url: str | None = None,
    openwa_api_key: str | None = None,
    google_sheet_id: str | None = None,
    google_sheet_tab: str | None = None,
    google_sheet_messages_tab: str | None = None,
    google_sheet_analytics_tab: str | None = None,
    google_sheet_old_tab: str | None = None,
    google_sheet_verification_tab: str | None = None,
    google_apps_script_url: str | None = None,
    google_apps_script_secret: str | None = None,
    google_sheet_auto_sync_enabled: bool | None = None,
    google_sheet_sync_interval_seconds: int | None = None,
    dashboard_refresh_seconds: int | None = None,
    sync_primary_env: bool = True,
) -> dict[str, Any]:
    clean_email = normalize_email(email)
    if not clean_email or "@" not in clean_email:
        raise ValueError("A valid user email is required.")

    existing = await get_workspace(conn, clean_email)
    is_new = existing is None
    base = existing or {
        "email": clean_email,
        "display_name": clean_email.split("@", 1)[0].title(),
        "password_hash": "",
        "role": "owner" if clean_email == primary_owner_email() else "user",
        "wa_business_number": "",
        "whatsapp_provider": "auto",
        "openwa_session_id": "",
        "openwa_base_url": "",
        "openwa_api_key": "",
        "google_sheet_id": "",
        "google_sheet_url": "",
        "google_sheet_tab": "WhatsAppLeads",
        "google_sheet_messages_tab": "WhatsAppMessages",
        "google_sheet_analytics_tab": "AnalyticsSummary",
        "google_sheet_old_tab": "OldSheetSnapshot",
        "google_sheet_verification_tab": "VerificationHistory",
        "google_apps_script_url": "",
        "google_apps_script_secret": "",
        "google_sheet_auto_sync_enabled": True,
        "google_sheet_sync_interval_seconds": 15,
        "dashboard_refresh_seconds": 2,
    }

    final_name = display_name.strip() if display_name is not None else str(base.get("display_name") or "")
    final_pwd_hash = password_hash if password_hash is not None else str(base.get("password_hash") or "")
    final_role = role if role in ("owner", "user") else str(base.get("role") or "user")
    final_wa = normalize_wa_number(wa_business_number) if wa_business_number is not None else str(base.get("wa_business_number") or "")
    final_prov = whatsapp_provider.strip().lower() if whatsapp_provider is not None else str(base.get("whatsapp_provider") or "auto")
    final_sid = openwa_session_id.strip() if openwa_session_id is not None else str(base.get("openwa_session_id") or "")
    final_owa_url = openwa_base_url.strip().rstrip("/") if openwa_base_url is not None else str(base.get("openwa_base_url") or "")
    final_owa_key = openwa_api_key.strip() if (openwa_api_key is not None and openwa_api_key.strip()) else str(base.get("openwa_api_key") or "")

    if google_sheet_id is not None:
        final_sid_sheet = extract_sheet_id(google_sheet_id)
        final_surl = sheet_url_for_id(final_sid_sheet)
    else:
        final_sid_sheet = extract_sheet_id(base.get("google_sheet_id"))
        final_surl = str(base.get("google_sheet_url") or "") or sheet_url_for_id(final_sid_sheet)

    final_tab = (google_sheet_tab or str(base.get("google_sheet_tab") or "WhatsAppLeads")).strip()
    final_msg_tab = (google_sheet_messages_tab or str(base.get("google_sheet_messages_tab") or "WhatsAppMessages")).strip()
    final_ana_tab = (google_sheet_analytics_tab or str(base.get("google_sheet_analytics_tab") or "AnalyticsSummary")).strip()
    final_old_tab = (google_sheet_old_tab or str(base.get("google_sheet_old_tab") or "OldSheetSnapshot")).strip()
    final_ver_tab = (google_sheet_verification_tab or str(base.get("google_sheet_verification_tab") or "VerificationHistory")).strip()
    final_gas_url = google_apps_script_url.strip() if google_apps_script_url is not None else str(base.get("google_apps_script_url") or "")
    final_gas_sec = google_apps_script_secret.strip() if (google_apps_script_secret is not None and google_apps_script_secret.strip()) else str(base.get("google_apps_script_secret") or "")
    final_auto = bool(google_sheet_auto_sync_enabled) if google_sheet_auto_sync_enabled is not None else bool(base.get("google_sheet_auto_sync_enabled", True))
    final_int = max(5, min(30, int(google_sheet_sync_interval_seconds))) if google_sheet_sync_interval_seconds is not None else int(base.get("google_sheet_sync_interval_seconds") or 15)
    final_dash = max(2, min(30, int(dashboard_refresh_seconds))) if dashboard_refresh_seconds is not None else int(base.get("dashboard_refresh_seconds") or 2)

    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO user_workspaces (
                email, display_name, password_hash, role,
                wa_business_number, whatsapp_provider,
                openwa_session_id, openwa_base_url, openwa_api_key,
                google_sheet_id, google_sheet_url,
                google_sheet_tab, google_sheet_messages_tab, google_sheet_analytics_tab,
                google_sheet_old_tab, google_sheet_verification_tab,
                google_apps_script_url, google_apps_script_secret,
                google_sheet_auto_sync_enabled, google_sheet_sync_interval_seconds, dashboard_refresh_seconds,
                updated_at
            )
            VALUES (
                %s, %s, %s, %s,
                %s, %s,
                %s, %s, %s,
                %s, %s,
                %s, %s, %s,
                %s, %s,
                %s, %s,
                %s, %s, %s,
                NOW()
            )
            ON CONFLICT (email) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                password_hash = CASE WHEN EXCLUDED.password_hash <> '' THEN EXCLUDED.password_hash ELSE user_workspaces.password_hash END,
                role = EXCLUDED.role,
                wa_business_number = EXCLUDED.wa_business_number,
                whatsapp_provider = EXCLUDED.whatsapp_provider,
                openwa_session_id = EXCLUDED.openwa_session_id,
                openwa_base_url = EXCLUDED.openwa_base_url,
                openwa_api_key = EXCLUDED.openwa_api_key,
                google_sheet_id = EXCLUDED.google_sheet_id,
                google_sheet_url = EXCLUDED.google_sheet_url,
                google_sheet_tab = EXCLUDED.google_sheet_tab,
                google_sheet_messages_tab = EXCLUDED.google_sheet_messages_tab,
                google_sheet_analytics_tab = EXCLUDED.google_sheet_analytics_tab,
                google_sheet_old_tab = EXCLUDED.google_sheet_old_tab,
                google_sheet_verification_tab = EXCLUDED.google_sheet_verification_tab,
                google_apps_script_url = EXCLUDED.google_apps_script_url,
                google_apps_script_secret = EXCLUDED.google_apps_script_secret,
                google_sheet_auto_sync_enabled = EXCLUDED.google_sheet_auto_sync_enabled,
                google_sheet_sync_interval_seconds = EXCLUDED.google_sheet_sync_interval_seconds,
                dashboard_refresh_seconds = EXCLUDED.dashboard_refresh_seconds,
                updated_at = NOW()
            """,
            (
                clean_email, final_name, final_pwd_hash, final_role,
                final_wa, final_prov,
                final_sid, final_owa_url, final_owa_key,
                final_sid_sheet, final_surl,
                final_tab, final_msg_tab, final_ana_tab,
                final_old_tab, final_ver_tab,
                final_gas_url, final_gas_sec,
                final_auto, final_int, final_dash,
            ),
        )
        await conn.commit()
        await cur.execute("SELECT * FROM user_workspaces WHERE email = %s", (clean_email,))
        saved = await cur.fetchone()

    if sync_primary_env and clean_email == primary_owner_email():
        from app.services.env_sync import persist_env_updates

        env_updates = {
            "WA_BUSINESS_NUMBER": final_wa,
            "WHATSAPP_PROVIDER": final_prov,
            "OPENWA_SESSION_ID": final_sid,
            "GOOGLE_SHEET_ID": final_sid_sheet,
            "GOOGLE_SHEET_TAB": final_tab,
            "GOOGLE_SHEET_MESSAGES_TAB": final_msg_tab,
            "GOOGLE_SHEET_ANALYTICS_TAB": final_ana_tab,
            "GOOGLE_APPS_SCRIPT_URL": final_gas_url,
            "GOOGLE_SHEET_AUTO_SYNC_ENABLED": "true" if final_auto else "false",
            "GOOGLE_SHEET_SYNC_INTERVAL_SECONDS": str(final_int),
            "DASHBOARD_REFRESH_SECONDS": str(final_dash),
        }
        if final_owa_url:
            env_updates["OPENWA_BASE_URL"] = final_owa_url
        if openwa_api_key and openwa_api_key.strip():
            env_updates["OPENWA_API_KEY"] = openwa_api_key.strip()
        if google_apps_script_secret and google_apps_script_secret.strip():
            env_updates["GOOGLE_APPS_SCRIPT_SECRET"] = google_apps_script_secret.strip()
        persist_env_updates(
            env_updates,
            allow_empty_keys=("WA_BUSINESS_NUMBER", "OPENWA_SESSION_ID", "GOOGLE_SHEET_ID", "GOOGLE_APPS_SCRIPT_URL"),
        )

    return {**(saved or {}), "created": is_new}


async def resolve_workspace_for_webhook(
    conn: Any,
    *,
    session_id: str = "",
    business_phone: str = "",
    workspace_email: str = "",
    sheet_id: str = "",
) -> dict[str, Any] | None:
    """Match incoming WhatsApp / Sheet webhook event to the owning user workspace."""
    await ensure_primary_workspace(conn)
    clean_email = normalize_email(workspace_email)
    if clean_email:
        ws = await get_workspace(conn, clean_email)
        if ws:
            return ws
    clean_sheet = extract_sheet_id(sheet_id)
    clean_sid = str(session_id or "").strip()
    digits = "".join(ch for ch in str(business_phone or "") if ch.isdigit())
    async with conn.cursor() as cur:
        if clean_sheet:
            await cur.execute("SELECT * FROM user_workspaces WHERE google_sheet_id = %s LIMIT 1", (clean_sheet,))
            row = await cur.fetchone()
            if row:
                return row
        if clean_sid:
            await cur.execute("SELECT * FROM user_workspaces WHERE openwa_session_id = %s LIMIT 1", (clean_sid,))
            row = await cur.fetchone()
            if row:
                return row
        if len(digits) >= 7:
            target = f"+{digits}"
            await cur.execute("SELECT * FROM user_workspaces WHERE wa_business_number = %s LIMIT 1", (target,))
            row = await cur.fetchone()
            if row:
                return row
    return await get_workspace(conn, primary_owner_email())
