import hashlib
import hmac
import json
import time
from contextlib import asynccontextmanager

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.auth import authenticate_owner_token, create_access_token, hash_password
from app.config import settings
from app.main import app


class _FakeCursor:
    def __init__(self, executed: list):
        self.executed = executed

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, sql, params=None):
        self.executed.append((sql, params))

    async def fetchall(self):
        return []

    async def fetchone(self):
        return None


class _FakeConn:
    def __init__(self, executed: list):
        self.executed = executed

    def cursor(self):
        return _FakeCursor(self.executed)

    async def commit(self):
        pass

    async def set_autocommit(self, value):
        pass


def test_health_endpoint():
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "observe_only_mode" in body
    assert "auto_send_enabled" in body
    assert body["model"] == settings.gemini_model


def test_protected_routes_require_jwt():
    with TestClient(app) as client:
        assert client.get("/analytics/summary").status_code == 401
        assert client.get("/automation/status").status_code == 401
        assert client.get("/drafts").status_code == 401
        assert client.get("/chats").status_code == 401
        assert client.get("/leads").status_code == 401
        assert client.get("/knowledge").status_code == 401


def test_login_with_hashed_password(monkeypatch):
    pw = "SuperSecret#2026"
    monkeypatch.setattr(settings, "owner_email", "owner@omission.in")
    monkeypatch.setattr(settings, "owner_password_hash", hash_password(pw))

    with TestClient(app) as client:
        bad = client.post("/auth/login", json={"email": "owner@omission.in", "password": "wrong"})
        assert bad.status_code == 401
        ok = client.post("/auth/login", json={"email": "owner@omission.in", "password": pw})
        assert ok.status_code == 200
        assert ok.json()["token_type"] == "bearer"
        assert ok.json()["access_token"]


def test_webhook_rejects_bad_sig_and_queues_valid_event(monkeypatch):
    secret = "whsec_test_abc"
    monkeypatch.setattr(settings, "ycloud_webhook_secret", secret)

    monkeypatch.setattr(settings, "target_lead_phone", "+919999999999")
    executed: list = []

    @asynccontextmanager
    async def _fake_conn():
        yield _FakeConn(executed)

    from app.api import webhooks as wh_mod

    monkeypatch.setattr(wh_mod.pool, "connection", _fake_conn)

    payload = json.dumps(
        {
            "id": "evt_1001",
            "type": "whatsapp.inbound_message.received",
            "whatsappInboundMessage": {"from": "+919999999999", "type": "text", "text": {"body": "Hi"}},
        }
    ).encode("utf-8")

    with TestClient(app) as client:
        r_bad = client.post(
            "/webhooks/ycloud",
            content=payload,
            headers={"Content-Type": "application/json", "YCloud-Signature": "t=1,s=bad"},
        )
        assert r_bad.status_code == 401

        ts = str(int(time.time()))
        sig = hmac.new(secret.encode(), ts.encode() + b"." + payload, hashlib.sha256).hexdigest()
        r_ok = client.post(
            "/webhooks/ycloud",
            content=payload,
            headers={"Content-Type": "application/json", "YCloud-Signature": f"t={ts},s={sig}"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"status": "ok"}

    assert len(executed) == 1
    assert "on conflict (id) do nothing" in executed[0][0].lower()
    assert "insert into jobs" in executed[0][0].lower()
    assert executed[0][1][0] == "evt_1001"


def test_jwt_allows_authenticated_list_drafts(monkeypatch):
    executed: list = []

    @asynccontextmanager
    async def _fake_conn():
        yield _FakeConn(executed)

    from app.api import drafts as drafts_mod

    monkeypatch.setattr(drafts_mod.pool, "connection", _fake_conn)
    token, _ = create_access_token(settings.owner_email)

    with TestClient(app) as client:
        resp = client.get("/drafts", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "count": 0}


def test_automation_mode_switch_roundtrip(monkeypatch):
    monkeypatch.setattr(settings, "manual_chat_only", False)
    monkeypatch.setattr(settings, "observe_only_mode", True)
    monkeypatch.setattr(settings, "auto_send_enabled", False)
    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        r1 = client.post("/automation/mode", headers=headers, json={"mode": "hybrid"})
        assert r1.status_code == 200
        assert r1.json()["observe_only_mode"] is False
        assert r1.json()["auto_send_enabled"] is True

        r2 = client.post("/automation/mode", headers=headers, json={"mode": "observe"})
        assert r2.status_code == 200
        assert r2.json()["observe_only_mode"] is True
        assert r2.json()["auto_send_enabled"] is False


def test_manual_chat_only_blocks_manual_sends(monkeypatch):
    monkeypatch.setattr(settings, "manual_chat_only", True)
    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        direct = client.post(
            "/automation/send-whatsapp",
            headers=headers,
            json={"contact_id": "00000000-0000-0000-0000-000000000001", "message": "Hello"},
        )
        approval = client.post(
            "/drafts/00000000-0000-0000-0000-000000000001/approve",
            headers=headers,
            json={},
        )

    assert direct.status_code == 409
    assert approval.status_code == 409


def test_supabase_auth_token_is_accepted_for_configured_owner(monkeypatch):
    from app import auth as auth_module

    monkeypatch.setattr(settings, "owner_email", "owner@omission.in")
    monkeypatch.setattr(auth_module, "_decode_local_token", lambda _token: None)
    monkeypatch.setattr(
        auth_module,
        "_decode_supabase_token",
        lambda _token: {
            "sub": "user-123",
            "email": "OWNER@OMISSION.IN",
            "role": "authenticated",
        },
    )

    payload = authenticate_owner_token("supabase-user-access-token")

    assert payload["role"] == "owner"
    assert payload["auth_provider"] == "supabase"
    assert payload["sub"] == "user-123"


def test_supabase_auth_token_is_rejected_for_non_owner(monkeypatch):
    from app import auth as auth_module

    monkeypatch.setattr(settings, "owner_email", "owner@omission.in")
    monkeypatch.setattr(auth_module, "_decode_local_token", lambda _token: None)
    monkeypatch.setattr(
        auth_module,
        "_decode_supabase_token",
        lambda _token: {
            "sub": "user-456",
            "email": "another-user@example.com",
            "role": "authenticated",
        },
    )

    with pytest.raises(HTTPException) as exc:
        authenticate_owner_token("other-user-access-token")

    assert exc.value.status_code == 403


def test_supabase_admin_client_prefers_new_secret_key(monkeypatch):
    from app.services import supabase_client

    calls = []
    monkeypatch.setattr(settings, "supabase_url", "https://project.supabase.co")
    monkeypatch.setattr(settings, "supabase_secret_key", "sb_secret_test")
    monkeypatch.setattr(settings, "supabase_service_role_key", "legacy_key")
    monkeypatch.setattr(
        supabase_client,
        "create_client",
        lambda url, key: calls.append((url, key)) or "fake-admin-client",
    )
    supabase_client.get_supabase_admin_client.cache_clear()
    try:
        assert supabase_client.get_supabase_admin_client() == "fake-admin-client"
        assert calls == [("https://project.supabase.co", "sb_secret_test")]
    finally:
        supabase_client.get_supabase_admin_client.cache_clear()
