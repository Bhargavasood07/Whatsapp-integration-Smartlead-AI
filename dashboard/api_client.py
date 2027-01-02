import os
from typing import Any

import httpx
import streamlit as st

import ui_theme

API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")


def _headers() -> dict[str, str]:
    token = st.session_state.get("token")
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def login(email: str, password: str) -> dict[str, Any]:
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            f"{API_BASE_URL}/auth/login",
            json={"email": email, "password": password},
        )
        resp.raise_for_status()
        return resp.json()


def get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(f"{API_BASE_URL}{path}", headers=_headers(), params=params)
        resp.raise_for_status()
        return resp.json()


def get_bytes(path: str, params: dict[str, Any] | None = None) -> bytes:
    with httpx.Client(timeout=25.0) as client:
        resp = client.get(f"{API_BASE_URL}{path}", headers=_headers(), params=params)
        resp.raise_for_status()
        return resp.content


def post(path: str, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
    with httpx.Client(timeout=25.0) as client:
        resp = client.post(
            f"{API_BASE_URL}{path}",
            headers=_headers(),
            json=json_body or {},
        )
        resp.raise_for_status()
        return resp.json()


def put(path: str, json_body: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(timeout=25.0) as client:
        resp = client.put(f"{API_BASE_URL}{path}", headers=_headers(), json=json_body)
        resp.raise_for_status()
        return resp.json()


def patch(path: str, json_body: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(timeout=20.0) as client:
        resp = client.patch(f"{API_BASE_URL}{path}", headers=_headers(), json=json_body)
        resp.raise_for_status()
        return resp.json()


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
