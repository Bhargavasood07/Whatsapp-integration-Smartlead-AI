"""High-speed HTTP API client with automatic Embedded FastAPI fallback for Streamlit Cloud."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.parse

import httpx
import streamlit as st

import ui_theme

_SECRET_KEYS = (
    "API_BASE_URL",
    "OWNER_EMAIL",
    "OWNER_PASSWORD",
    "OWNER_PASSWORD_HASH",
    "JWT_SECRET",
    "DATABASE_URL",
    "LOCAL_DEMO_MODE",
    "WA_BUSINESS_NUMBER",
    "GOOGLE_SHEET_ID",
    "GOOGLE_SHEET_TAB",
    "GOOGLE_SHEET_MESSAGES_TAB",
    "GOOGLE_SHEET_ANALYTICS_TAB",
    "GOOGLE_SHEET_OLD_TAB",
    "GOOGLE_SHEET_VERIFICATION_TAB",
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    "GOOGLE_SERVICE_ACCOUNT_JSON",
    "GOOGLE_APPS_SCRIPT_URL",
    "GOOGLE_APPS_SCRIPT_SECRET",
    "GOOGLE_SHEET_AUTO_SYNC_ENABLED",
    "GOOGLE_SHEET_SYNC_INTERVAL_SECONDS",
    "DASHBOARD_REFRESH_SECONDS",
    "EXCEL_SYNC_ENABLED",
    "N8N_PUBLIC_URL",
    "N8N_WEBHOOK_SECRET",
    "OPENWA_API_KEY",
    "OPENWA_BASE_URL",
    "GEMINI_API_KEY",
    "SHEETS_SNAPSHOT_DIR",
)


def _sync_streamlit_secrets_to_env() -> None:
    """Copy Streamlit Cloud Secrets into os.environ (never overwriting explicit process env)."""
    try:
        secrets_obj = st.secrets
    except Exception:
        return

    for key in _SECRET_KEYS:
        try:
            if key in secrets_obj and secrets_obj[key] is not None and str(secrets_obj[key]).strip():
                os.environ.setdefault(key, str(secrets_obj[key]).strip())
        except Exception:
            pass

    try:
        nested = secrets_obj.get("smartlead")
        if isinstance(nested, dict):
            for key, val in nested.items():
                if val is not None and str(val).strip():
                    os.environ.setdefault(str(key), str(val).strip())
    except Exception:
        pass

    try:
        gcp_sa = secrets_obj.get("gcp_service_account")
        if gcp_sa:
            sa_dict = dict(gcp_sa)
            if sa_dict.get("client_email") and sa_dict.get("private_key"):
                os.environ.setdefault("GOOGLE_SERVICE_ACCOUNT_JSON", json.dumps(sa_dict))
    except Exception:
        pass


_sync_streamlit_secrets_to_env()
API_BASE_URL = (os.getenv("API_BASE_URL") or "http://localhost:8000").strip().rstrip("/")

_CACHE_LOCK = threading.Lock()
_BACKEND_STATE: dict[str, Any] = {
    "url": "",
    "configured_url": API_BASE_URL,
    "is_embedded": False,
    "fallback_reason": "",
    "checked_at": 0.0,
}


def is_cloud_runtime() -> bool:
    """True when running inside Streamlit Community Cloud / headless Linux container without .env."""
    repo_root = Path(__file__).resolve().parents[1]
    has_env = (repo_root / ".env").exists() or (repo_root / "backend" / ".env").exists()
    return not has_env


def clear_backend_cache() -> None:
    with _CACHE_LOCK:
        _BACKEND_STATE.update({"url": "", "checked_at": 0.0, "fallback_reason": ""})


@st.cache_resource(show_spinner=False)
def _shared_http_client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(25.0, connect=4.5),
        limits=httpx.Limits(max_keepalive_connections=16, max_connections=40),
        follow_redirects=True,
    )


def _probe_health(url: str, timeout: float = 1.1) -> bool:
    try:
        resp = _shared_http_client().get(f"{url.rstrip('/')}/health", timeout=timeout)
        return resp.status_code == 200
    except Exception:
        return False


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@st.cache_resource(show_spinner=False)
def _start_embedded_fastapi_server() -> str:
    """Boot an in-process FastAPI + SQLite + 15s sync server when no external API is reachable."""
    import uvicorn

    repo_root = Path(__file__).resolve().parents[1]
    backend_dir = repo_root / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    _sync_streamlit_secrets_to_env()
    has_env_file = (repo_root / ".env").exists() or (backend_dir / ".env").exists()

    if not has_env_file:
        tmp_root = Path(tempfile.gettempdir()) / "smartlead_cloud"
        tmp_root.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("DATABASE_URL", f"sqlite:///{(tmp_root / 'smartlead_cloud.db').as_posix()}")
        os.environ.setdefault("SHEETS_SNAPSHOT_DIR", str(tmp_root / "sheet_snapshots"))
        os.environ.setdefault("LOCAL_DEMO_MODE", "true")
        os.environ.setdefault("EXCEL_SYNC_ENABLED", "false")
        os.environ.setdefault("GOOGLE_SHEET_ID", "1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98")
        os.environ.setdefault("GOOGLE_SHEET_AUTO_SYNC_ENABLED", "true")
        os.environ.setdefault("GOOGLE_SHEET_SYNC_INTERVAL_SECONDS", "15")
        os.environ.setdefault("DASHBOARD_REFRESH_SECONDS", "8")
    elif not os.getenv("DATABASE_URL"):
        local_db = repo_root / "smartlead_local.db"
        os.environ.setdefault("DATABASE_URL", f"sqlite:///{local_db.as_posix()}")
        os.environ.setdefault("LOCAL_DEMO_MODE", "true")

    os.environ.setdefault("SMARTLEAD_ENABLE_INAPP_SYNC", "true")

    from app.main import app as fastapi_app

    port = _pick_free_port()
    config = uvicorn.Config(
        fastapi_app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, name="smartlead-embedded-api", daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if _probe_health(base_url, timeout=0.6):
            return base_url
        time.sleep(0.15)
    raise RuntimeError(f"Embedded FastAPI server failed healthcheck on {base_url} within 25s")


def _configured_base_url() -> str:
    try:
        if st.session_state.get("live_api_base_url"):
            override = str(st.session_state["live_api_base_url"]).strip().rstrip("/")
            if override.startswith(("http://", "https://")):
                return override
    except Exception:
        pass
    return (os.getenv("API_BASE_URL") or API_BASE_URL or "http://localhost:8000").strip().rstrip("/")


def _resolve_base_url(*, force_recheck: bool = False) -> str:
    configured = _configured_base_url()
    now = time.monotonic()

    with _CACHE_LOCK:
        cached_url = _BACKEND_STATE["url"]
        cached_cfg = _BACKEND_STATE.get("configured_url", "")
        is_embedded = bool(_BACKEND_STATE["is_embedded"])
        age = now - float(_BACKEND_STATE["checked_at"])
        ttl = 45.0 if is_embedded else 15.0
        if not force_recheck and cached_url and cached_cfg == configured and age < ttl:
            return cached_url

    is_local = "localhost" in configured or "127.0.0.1" in configured
    probe_timeout = 1.0 if is_local else 5.0
    reachable = _probe_health(configured, timeout=probe_timeout)
    if not reachable and not is_local:
        reachable = _probe_health(configured, timeout=probe_timeout)
    if reachable:
        with _CACHE_LOCK:
            _BACKEND_STATE.update(
                {
                    "url": configured,
                    "configured_url": configured,
                    "is_embedded": False,
                    "fallback_reason": "",
                    "checked_at": now,
                }
            )
        return configured

    fallback_msg = "" if is_local else f"Configured remote API `{configured}` was unreachable; using Embedded Cloud fallback."
    embedded_url = _start_embedded_fastapi_server()
    with _CACHE_LOCK:
        _BACKEND_STATE.update(
            {
                "url": embedded_url,
                "configured_url": configured,
                "is_embedded": True,
                "fallback_reason": fallback_msg,
                "checked_at": now,
            }
        )
    return embedded_url


def is_embedded_backend() -> bool:
    with _CACHE_LOCK:
        return bool(_BACKEND_STATE.get("is_embedded"))


def backend_connection_info() -> dict[str, Any]:
    with _CACHE_LOCK:
        return {
            "url": _BACKEND_STATE.get("url") or "",
            "configured_url": _BACKEND_STATE.get("configured_url") or API_BASE_URL,
            "is_embedded": bool(_BACKEND_STATE.get("is_embedded")),
            "fallback_reason": _BACKEND_STATE.get("fallback_reason") or "",
            "is_cloud": is_cloud_runtime(),
        }


def connect_live_backend_url(url: str, *, email: str = "", password: str = "") -> tuple[bool, str]:
    """Validate and switch active session onto a live HTTPS FastAPI backend URL."""
    clean = url.strip().rstrip("/")
    if not clean.startswith(("http://", "https://")):
        return False, "Enter a valid URL starting with http:// or https://"
    if not _probe_health(clean, timeout=6.0):
        return False, f"Could not reach `{clean}/health`. Confirm the backend/tunnel is online."
    st.session_state["live_api_base_url"] = clean
    clear_backend_cache()
    try:
        st.cache_data.clear()
    except Exception:
        pass
    if email and password:
        try:
            resp = _shared_http_client().post(
                f"{clean}/auth/login",
                json={"email": email.strip(), "password": password},
                timeout=15.0,
            )
            resp.raise_for_status()
            data = resp.json()
            st.session_state["token"] = data["access_token"]
            st.session_state["owner_email"] = email.strip()
        except Exception as exc:
            return True, f"Connected to `{clean}`, please re-sign in once to refresh your token ({exc})."
    return True, f"Connected live to `{clean}`!"


def backend_mode_label() -> str:
    with _CACHE_LOCK:
        if _BACKEND_STATE["is_embedded"]:
            return "Embedded Cloud Sandbox" if is_cloud_runtime() else "Embedded FastAPI Store"
        if _BACKEND_STATE["url"]:
            return "Connected FastAPI Server"
    return "Connecting"


def _headers() -> dict[str, str]:
    token = st.session_state.get("token")
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _request(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> httpx.Response:
    base = _resolve_base_url()
    client = _shared_http_client()
    try:
        resp = client.request(
            method,
            f"{base}{path}",
            headers=headers,
            params=params,
            json=json_body,
            timeout=timeout,
        )
    except httpx.TransportError:
        base = _resolve_base_url(force_recheck=True)
        resp = client.request(
            method,
            f"{base}{path}",
            headers=headers,
            params=params,
            json=json_body,
            timeout=timeout,
        )
    resp.raise_for_status()
    return resp


def format_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            detail = exc.response.json().get("detail")
            if detail:
                return str(detail)
        except Exception:
            pass
        return f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
    return str(exc)


def login(email: str, password: str) -> dict[str, Any]:
    resp = _request(
        "POST",
        "/auth/login",
        json_body={"email": email.strip(), "password": password},
        timeout=15.0,
    )
    return resp.json()


def register(
    email: str,
    password: str,
    *,
    display_name: str = "",
    wa_business_number: str = "",
    google_sheet_id: str = "",
    auto_create_sheet: bool = True,
) -> dict[str, Any]:
    resp = _request(
        "POST",
        "/auth/register",
        json_body={
            "email": email.strip(),
            "password": password,
            "display_name": display_name.strip(),
            "wa_business_number": wa_business_number.strip(),
            "google_sheet_id": google_sheet_id.strip(),
            "auto_create_sheet": bool(auto_create_sheet),
        },
        timeout=25.0,
    )
    return resp.json()


def switch_workspace(target_email: str) -> dict[str, Any]:
    encoded = urllib.parse.quote(target_email.strip().lower(), safe="")
    data = post(f"/workspaces/{encoded}/switch", {})
    if data.get("access_token"):
        st.session_state["token"] = data["access_token"]
        st.session_state["owner_email"] = (data.get("workspace") or {}).get("email") or target_email.strip().lower()
        try:
            st.cache_data.clear()
        except Exception:
            pass
    return data


def get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return _request("GET", path, headers=_headers(), params=params, timeout=20.0).json()


def get_bytes(path: str, params: dict[str, Any] | None = None) -> bytes:
    return _request("GET", path, headers=_headers(), params=params, timeout=25.0).content


def post(path: str, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
    return _request("POST", path, headers=_headers(), json_body=json_body or {}, timeout=25.0).json()


def put(path: str, json_body: dict[str, Any]) -> dict[str, Any]:
    return _request("PUT", path, headers=_headers(), json_body=json_body, timeout=25.0).json()


def patch(path: str, json_body: dict[str, Any]) -> dict[str, Any]:
    return _request("PATCH", path, headers=_headers(), json_body=json_body, timeout=20.0).json()


def get_health_safe() -> dict[str, Any] | None:
    try:
        return get("/health")
    except Exception:
        return None


def require_login() -> bool:
    ui_theme.render_sidebar(get_health_safe())
    if st.session_state.get("token"):
        return True
    st.warning("Please sign in on the Home page first.")
    st.stop()
    return False
