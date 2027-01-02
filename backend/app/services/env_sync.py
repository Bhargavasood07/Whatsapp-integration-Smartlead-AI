"""Safe .env persistence and live runtime Settings hot-reload helper."""

import logging
import os
from pathlib import Path
from typing import Iterable

from app.config import settings

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = BACKEND_DIR.parent
DEFAULT_ENV_FILES: tuple[Path, ...] = (ROOT_DIR / ".env", BACKEND_DIR / ".env")

_ENV_TO_SETTING: dict[str, str] = {
    "YCLOUD_API_KEY": "ycloud_api_key",
    "YCLOUD_WEBHOOK_SECRET": "ycloud_webhook_secret",
    "YCLOUD_BASE_URL": "ycloud_base_url",
    "WA_BUSINESS_NUMBER": "wa_business_number",
    "WHATSAPP_VERIFY_TOKEN": "whatsapp_verify_token",
    "WHATSAPP_APP_SECRET": "whatsapp_app_secret",
    "WHAPI_API_TOKEN": "whapi_api_token",
    "WHAPI_BASE_URL": "whapi_base_url",
    "WHAPI_WEBHOOK_SECRET": "whapi_webhook_secret",
    "OPENWA_API_KEY": "openwa_api_key",
    "OPENWA_BASE_URL": "openwa_base_url",
    "OPENWA_SESSION_ID": "openwa_session_id",
    "OPENWA_WEBHOOK_SECRET": "openwa_webhook_secret",
    "WHATSAPP_PROVIDER": "whatsapp_provider",
    "GEMINI_API_KEY": "gemini_api_key",
    "GOOGLE_SHEET_ID": "google_sheet_id",
    "GOOGLE_SERVICE_ACCOUNT_FILE": "google_service_account_file",
    "GOOGLE_SERVICE_ACCOUNT_JSON": "google_service_account_json",
    "GOOGLE_SHEET_TAB": "google_sheet_tab",
    "GOOGLE_SHEET_MESSAGES_TAB": "google_sheet_messages_tab",
    "GOOGLE_SHEET_ANALYTICS_TAB": "google_sheet_analytics_tab",
    "GOOGLE_APPS_SCRIPT_URL": "google_apps_script_url",
    "GOOGLE_APPS_SCRIPT_SECRET": "google_apps_script_secret",
    "GOOGLE_SHEET_AUTO_SYNC_ENABLED": "google_sheet_auto_sync_enabled",
    "GOOGLE_SHEET_SYNC_INTERVAL_SECONDS": "google_sheet_sync_interval_seconds",
    "DASHBOARD_REFRESH_SECONDS": "dashboard_refresh_seconds",
    "N8N_BASE_URL": "n8n_base_url",
    "N8N_PUBLIC_URL": "n8n_public_url",
    "TARGET_LEAD_PHONE": "target_lead_phone",
    "TARGET_LEAD_NAME": "target_lead_name",
    "SINGLE_USER_LOCK_ENABLED": "single_user_lock_enabled",
    "MANUAL_CHAT_ONLY": "manual_chat_only",
    "ANALYSIS_DEBOUNCE_SECONDS": "analysis_debounce_seconds",
    "FREEMODEL_EXECUTION_MODE": "freemodel_execution_mode",
    "FREEMODEL_WORKFLOW_ID": "freemodel_workflow_id",
    "FREEMODEL_BASE_URL": "freemodel_base_url",
    "FREEMODEL_API_KEY": "freemodel_api_key",
    "EXCEL_SYNC_ENABLED": "excel_sync_enabled",
    "EXCEL_LOCAL_FILE_PATH": "excel_local_file_path",
    "EXCEL_CLIENT_ID": "excel_client_id",
    "EXCEL_TENANT_ID": "excel_tenant_id",
    "EXCEL_TOKEN_ENCRYPTION_KEY": "excel_token_encryption_key",
    "EXCEL_WORKBOOK_PATH": "excel_workbook_path",
    "EXCEL_TABLE_NAME": "excel_table_name",
    "OWNER_EMAIL": "owner_email",
    "MS_CLIENT_ID": "ms_client_id",
    "MS_CLIENT_SECRET": "ms_client_secret",
    "MS_TENANT_ID": "ms_tenant_id",
    "MS_REDIRECT_URI": "ms_redirect_uri",
    "MS_REFRESH_TOKEN": "ms_refresh_token",
    "MS_EXCEL_FILE_PATH": "ms_excel_file_path",
    "MS_EXCEL_TABLE_NAME": "ms_excel_table_name",
}
_BOOL_ENV_KEYS = {
    "SINGLE_USER_LOCK_ENABLED",
    "MANUAL_CHAT_ONLY",
    "OBSERVE_ONLY_MODE",
    "EXCEL_SYNC_ENABLED",
    "GOOGLE_SHEET_AUTO_SYNC_ENABLED",
}
_INT_ENV_KEYS = {
    "ANALYSIS_DEBOUNCE_SECONDS",
    "GOOGLE_SHEET_SYNC_INTERVAL_SECONDS",
    "DASHBOARD_REFRESH_SECONDS",
}

_last_seen_mtime_ns: int | None = None
try:
    primary_env = BACKEND_DIR / ".env"
    if primary_env.exists():
        _last_seen_mtime_ns = primary_env.stat().st_mtime_ns
except OSError:
    _last_seen_mtime_ns = None


def _sanitize_value(value: str) -> str:
    return value.replace("\r", "").replace("\n", "").strip()


def _format_env_line(key: str, value: str) -> str:
    clean = _sanitize_value(value)
    if any(ch in clean for ch in (" ", "\t", "#", '"')):
        escaped = clean.replace('"', '\\"')
        return f'{key}="{escaped}"'
    return f"{key}={clean}"


def _parse_env_text(text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
            v = v[1:-1]
        parsed[k] = v
    return parsed


def upsert_env_file(path: Path, updates: dict[str, str]) -> None:
    """Update or append env keys in `path` while preserving unrelated lines and comments."""
    existing_lines: list[str] = []
    if path.exists():
        existing_lines = path.read_text(encoding="utf-8").splitlines()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)

    pending = {k: _sanitize_value(v) for k, v in updates.items() if v is not None}
    new_lines: list[str] = []
    seen: set[str] = set()

    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in pending:
                new_lines.append(_format_env_line(key, pending[key]))
                seen.add(key)
                continue
        new_lines.append(line)

    for key, val in pending.items():
        if key not in seen:
            new_lines.append(_format_env_line(key, val))

    path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def apply_runtime_settings(updates: dict[str, str]) -> None:
    """Update in-memory Settings and process environment without requiring a restart."""
    from app.services.gemini import gemini_service

    for env_key, raw_val in updates.items():
        val = _sanitize_value(raw_val)
        os.environ[env_key] = val
        attr = _ENV_TO_SETTING.get(env_key)
        if attr and hasattr(settings, attr):
            if env_key in _BOOL_ENV_KEYS:
                setattr(settings, attr, val.lower() in ("1", "true", "yes", "on"))
            elif env_key in _INT_ENV_KEYS:
                try:
                    setattr(settings, attr, max(0, int(val)))
                except ValueError:
                    pass
            else:
                setattr(settings, attr, val)

    if "GEMINI_API_KEY" in updates:
        gemini_service.api_key = settings.gemini_api_key
        gemini_service._client = None


def persist_env_updates(
    updates: dict[str, str],
    env_files: Iterable[Path] | None = None,
    allow_empty_keys: Iterable[str] | None = None,
) -> list[str]:
    """Persist env updates to `.env` files and hot-reload runtime settings."""
    global _last_seen_mtime_ns
    allow_empty = set(allow_empty_keys or ())
    clean_updates = {
        k: _sanitize_value(v)
        for k, v in updates.items()
        if _sanitize_value(v) or k in allow_empty
    }
    if not clean_updates:
        return []

    targets = (
        list(env_files)
        if env_files is not None
        else ([p for p in DEFAULT_ENV_FILES if p.exists()] or [BACKEND_DIR / ".env"])
    )
    written: list[str] = []
    for target in targets:
        try:
            upsert_env_file(target, clean_updates)
            written.append(str(target))
        except OSError as exc:
            logger.debug("Skipping .env write for %s (%s)", target, exc)

    apply_runtime_settings(clean_updates)

    primary_env = BACKEND_DIR / ".env"
    try:
        if primary_env.exists():
            _last_seen_mtime_ns = primary_env.stat().st_mtime_ns
    except OSError:
        pass

    return written


def refresh_settings_if_env_changed(env_file: Path | None = None) -> bool:
    """Reload managed keys into memory if the backend `.env` file was modified externally."""
    global _last_seen_mtime_ns
    target = env_file or (BACKEND_DIR / ".env")
    try:
        if not target.exists():
            return False
        mtime_ns = target.stat().st_mtime_ns
    except OSError:
        return False

    if _last_seen_mtime_ns is not None and mtime_ns == _last_seen_mtime_ns:
        return False

    _last_seen_mtime_ns = mtime_ns
    parsed = _parse_env_text(target.read_text(encoding="utf-8"))
    to_apply = {k: parsed[k] for k in _ENV_TO_SETTING if k in parsed}
    if to_apply:
        apply_runtime_settings(to_apply)
        logger.info("Hot-reloaded updated runtime configuration from %s", target)
        return True
    return False
