import asyncio
import hashlib
import hmac
import json
import sqlite3
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.auth import create_access_token
from app.config import settings
from app.main import app
from app.services.openwa import OpenWAClient, extract_phone_from_openwa, normalize_openwa_chat_id
from app.services.whapi import get_whatsapp_client


def _sign_openwa(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_openwa_phone_and_jid_helpers():
    assert normalize_openwa_chat_id("+91 98765-43210") == "919876543210@c.us"
    assert normalize_openwa_chat_id("919876543210@s.whatsapp.net") == "919876543210@c.us"
    assert normalize_openwa_chat_id("919876543210@c.us") == "919876543210@c.us"
    assert normalize_openwa_chat_id("120363000000@g.us") == "120363000000@g.us"

    assert extract_phone_from_openwa("919876543210@c.us") == "+919876543210"
    assert extract_phone_from_openwa("998877665544@lid", "919811112222") == "+919811112222"
    assert extract_phone_from_openwa("998877665544@lid") == "998877665544@lid"


def test_openwa_webhook_signature_echo_lid_and_groups(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "openwa_webhook.db"
    secret = "openwa_test_secret_123456"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "openwa_webhook_secret", secret)
    monkeypatch.setattr(settings, "single_user_lock_enabled", False)
    monkeypatch.setattr(settings, "target_lead_phone", "")
    monkeypatch.setattr(settings, "target_lead_name", "")
    monkeypatch.setattr(pool, "dialect", "postgres")

    inbound_payload = {
        "event": "message.received",
        "sessionId": "sess-openwa-1",
        "timestamp": "2027-01-01T11:30:00Z",
        "data": {
            "id": "owa_in_1",
            "chatId": "112233445566@lid",
            "from": "112233445566@lid",
            "senderPhone": "919811113333",
            "body": "Hi! Need 35 custom wedding hampers for 18 Feb.",
            "type": "text",
            "timestamp": 1735689600,
            "fromMe": False,
            "isGroup": False,
            "contact": {"name": "Rhea Kapoor"},
        },
    }
    echo_payload = {
        "event": "message.sent",
        "sessionId": "sess-openwa-1",
        "data": {
            "id": "owa_echo_1",
            "chatId": "919811113333@c.us",
            "body": "Hi Rhea! Sharing details shortly.",
            "type": "text",
            "timestamp": 1735689660,
            "fromMe": True,
            "isGroup": False,
        },
    }
    group_payload = {
        "event": "message.received",
        "sessionId": "sess-openwa-1",
        "data": {
            "id": "owa_grp_1",
            "chatId": "120363000123@g.us",
            "from": "919800001111@c.us",
            "body": "Ignore group chat",
            "isGroup": True,
        },
    }

    with TestClient(app) as client:
        raw_in = json.dumps(inbound_payload).encode("utf-8")
        bad = client.post(
            "/webhooks/openwa",
            content=raw_in,
            headers={"Content-Type": "application/json", "X-OpenWA-Signature": "sha256=badhex"},
        )
        assert bad.status_code == 401

        ok_in = client.post(
            "/webhooks/openwa",
            content=raw_in,
            headers={
                "Content-Type": "application/json",
                "X-OpenWA-Signature": _sign_openwa(raw_in, secret),
            },
        )
        assert ok_in.status_code == 200
        assert ok_in.json()["events_queued"] == 1

        raw_echo = json.dumps(echo_payload).encode("utf-8")
        ok_echo = client.post(
            f"/webhooks/openwa?secret={secret}",
            content=raw_echo,
            headers={"Content-Type": "application/json"},
        )
        assert ok_echo.status_code == 200
        assert ok_echo.json()["events_queued"] == 1

        raw_grp = json.dumps(group_payload).encode("utf-8")
        ok_grp = client.post(
            "/webhooks/openwa",
            content=raw_grp,
            headers={
                "Content-Type": "application/json",
                "X-OpenWA-Signature": _sign_openwa(raw_grp, secret),
            },
        )
        assert ok_grp.status_code == 200
        assert ok_grp.json()["events_queued"] == 0
        assert ok_grp.json()["ignored_groups"] == 1


def test_connect_openwa_pairing_qr_and_roundtrip_sqlite(tmp_path, monkeypatch):
    from app.api import automation as auto_mod
    from app.db import pool
    from app.services.env_sync import persist_env_updates

    db_file = tmp_path / "openwa_roundtrip.db"
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "openwa_api_key", "")
    monkeypatch.setattr(settings, "openwa_session_id", "")
    monkeypatch.setattr(settings, "openwa_webhook_secret", "openwa_roundtrip_secret_999")
    monkeypatch.setattr(settings, "whatsapp_provider", "auto")
    monkeypatch.setattr(pool, "dialect", "postgres")
    monkeypatch.setattr(
        auto_mod,
        "persist_env_updates",
        lambda updates, **kw: persist_env_updates(updates, env_files=[env_file], **kw),
    )

    async def _fake_health(self):
        return {"status": "ok"}

    async def _fake_list_sessions(self):
        return []

    async def _fake_create_session(self, name: str = "smartlead"):
        assert name == "smartlead"
        return {"id": "sess-123", "name": "smartlead", "status": "created"}

    async def _fake_start_session(self, session_id: str):
        assert session_id == "sess-123"
        return {"id": "sess-123", "name": "smartlead", "status": "qr_ready", "phone": None}

    async def _fake_get_session(self, session_id: str):
        return {"id": "sess-123", "name": "smartlead", "status": "qr_ready", "phone": "919800001234"}

    async def _fake_get_qr(self, session_id: str):
        return {"qrCode": "data:image/png;base64,iVBORw0KGgo=", "status": "qr_ready"}

    async def _fake_list_webhooks(self, session_id: str):
        return [{"id": "wh-1", "url": "http://host.docker.internal:5678/webhook/openwa-lead-qualifier", "active": True}]

    async def _fake_register_webhook(self, session_id: str, webhook_url: str, secret=None, events=None):
        assert session_id == "sess-123"
        assert webhook_url == "http://host.docker.internal:5678/webhook/openwa-lead-qualifier"
        assert len(secret or "") >= 16
        return {"id": "wh-1", "url": webhook_url, "already_existed": False}

    async def _fake_pairing(self, session_id: str, phone_number: str):
        assert phone_number == "919876543210"
        return {"code": "ABCD-1234"}

    monkeypatch.setattr(OpenWAClient, "get_health", _fake_health)
    monkeypatch.setattr(OpenWAClient, "list_sessions", _fake_list_sessions)
    monkeypatch.setattr(OpenWAClient, "create_session", _fake_create_session)
    monkeypatch.setattr(OpenWAClient, "start_session", _fake_start_session)
    monkeypatch.setattr(OpenWAClient, "get_session", _fake_get_session)
    monkeypatch.setattr(OpenWAClient, "get_qr", _fake_get_qr)
    monkeypatch.setattr(OpenWAClient, "list_webhooks", _fake_list_webhooks)
    monkeypatch.setattr(OpenWAClient, "register_webhook_endpoint", _fake_register_webhook)
    monkeypatch.setattr(OpenWAClient, "request_pairing_code", _fake_pairing)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        conn_res = client.post(
            "/automation/connect-openwa",
            headers=headers,
            json={
                "openwa_api_key": "owa_k1_live_test_key_001",
                "openwa_base_url": "http://localhost:2785",
                "session_name": "smartlead",
                "webhook_route": "n8n",
            },
        )
        assert conn_res.status_code == 200
        cb = conn_res.json()
        assert cb["status"] == "connected"
        assert cb["provider"] == "openwa"
        assert cb["session_id"] == "sess-123"
        assert cb["qr_code"].startswith("data:image/png;base64,")

        written = env_file.read_text(encoding="utf-8")
        assert "OPENWA_API_KEY=owa_k1_live_test_key_001" in written
        assert "OPENWA_SESSION_ID=sess-123" in written
        assert "WHATSAPP_PROVIDER=openwa" in written

        assert isinstance(get_whatsapp_client(), OpenWAClient)

        sess_res = client.get("/automation/openwa-session", headers=headers)
        assert sess_res.status_code == 200
        sb = sess_res.json()
        assert sb["configured"] is True
        assert sb["status"] == "qr_ready"
        assert sb["qr_code"].startswith("data:image/png;base64,")

        pair_res = client.post(
            "/automation/openwa-pairing-code",
            headers=headers,
            json={"phone_number": "919876543210"},
        )
        assert pair_res.status_code == 200
        assert pair_res.json()["code"] == "ABCD-1234"

        rt = client.post(
            "/automation/test-webhook-roundtrip",
            headers=headers,
            json={
                "provider": "openwa",
                "phone": "+919855551111",
                "name": "Vikram",
                "text": "Want to order 45 wedding gift boxes for next Friday! Share UPI.",
            },
        )
        assert rt.status_code == 200
        rb = rt.json()
        assert rb["provider"] == "openwa"
        assert rb["signature_verified"] is True
        assert rb["worker_jobs_completed"] >= 2
        assert rb["lead"]["score"] == "Hot"

        st = client.get("/automation/agent-status", headers=headers).json()
        assert st["openwa_configured"] is True
        assert st["active_whatsapp_provider"] == "openwa"


def test_fetch_openwa_history_persists_to_db(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "openwa_history.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "openwa_api_key", "owa_k1_history")
    monkeypatch.setattr(settings, "openwa_session_id", "sess-hist")
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def _fake_list_chats(self, session_id: str, limit: int = 100, offset: int = 0):
        return [
            {"id": "919822223333@c.us", "name": "Neha", "isGroup": False, "kind": "contact"},
            {"id": "120363000555@g.us", "name": "Team Group", "isGroup": True, "kind": "group"},
        ]

    async def _fake_history(self, session_id: str, chat_id: str, limit: int = 50):
        assert chat_id == "919822223333@c.us"
        return [
            {
                "id": "owa_hist_1",
                "body": "Hi! Looking for 50 wedding hampers for next Friday, want to order.",
                "type": "text",
                "timestamp": "2027-01-01T10:00:00Z",
                "fromMe": False,
                "contact": {"name": "Neha"},
            },
            {
                "id": "owa_hist_2",
                "body": "Hi Neha, thanks for reaching out!",
                "type": "text",
                "timestamp": "2027-01-01T10:02:00Z",
                "fromMe": True,
            },
        ]

    monkeypatch.setattr(OpenWAClient, "list_chats", _fake_list_chats)
    monkeypatch.setattr(OpenWAClient, "get_chat_history", _fake_history)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        r1 = client.post(
            "/automation/fetch-openwa-history",
            headers=headers,
            json={"chat_limit": 5, "messages_per_chat": 20, "analyze": True},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["chats_scanned"] == 1
        assert b1["messages_fetched"] == 2
        assert b1["messages_inserted"] == 2
        assert b1["contacts_updated"] == 1

        # Idempotent re-fetch
        r2 = client.post(
            "/automation/fetch-openwa-history",
            headers=headers,
            json={"chat_limit": 5, "messages_per_chat": 20, "analyze": True},
        )
        assert r2.status_code == 200
        assert r2.json()["messages_inserted"] == 0

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE source = 'history'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM excel_message_sync WHERE status = 'pending'").fetchone()[0] == 2
    score = conn.execute(
        "SELECT l.score FROM leads l JOIN contacts c ON c.id = l.contact_id WHERE c.phone = '+919822223333'"
    ).fetchone()[0]
    assert score == "Hot"
    conn.close()


def test_openwa_client_http_transport(monkeypatch):
    monkeypatch.setattr(settings, "local_demo_mode", True)
    demo_client = OpenWAClient(api_key="", base_url="http://localhost:2785", session_id="s1")
    demo_out = asyncio.run(demo_client.send_text("+919811112222", "Demo msg", external_id="d1"))
    assert demo_out["demo"] is True

    requests_seen: list[tuple[str, str, dict | None]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-API-Key") == "owa_k1_secret_test"
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        requests_seen.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path == "/api/sessions/sess-1/webhooks":
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path == "/api/sessions/sess-1/webhooks":
            return httpx.Response(201, json={"id": "wh-new", "url": body["url"]})
        if request.method == "POST" and request.url.path == "/api/sessions/sess-1/messages/send-text":
            return httpx.Response(201, json={"id": "owa_sent_88", "status": "sent"})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    orig_async_client = httpx.AsyncClient

    class _MockAsyncClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)
    live = OpenWAClient(api_key="owa_k1_secret_test", base_url="http://localhost:2785", session_id="sess-1")
    reg = asyncio.run(live.register_webhook_endpoint("sess-1", "http://host.docker.internal:5678/webhook/openwa-lead-qualifier", secret="1234567890abcdef"))
    assert reg["already_existed"] is False
    sent = asyncio.run(live.send_text("+919811112222", "Hello OpenWA", external_id="ext_1"))
    assert sent["wamid"] == "owa_sent_88"
    monkeypatch.setattr(httpx, "AsyncClient", orig_async_client)
    assert any(m == "POST" and p.endswith("/messages/send-text") for m, p, _ in requests_seen)


def test_agent_status_replaces_placeholder_with_openwa_phone(tmp_path, monkeypatch):
    from app.api import automation as auto_mod
    from app.db import pool
    from app.services.env_sync import persist_env_updates

    db_file = tmp_path / "openwa_phone_sync.db"
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "openwa_api_key", "owa_k1_sync_phone")
    monkeypatch.setattr(settings, "openwa_session_id", "sess-ready-1")
    monkeypatch.setattr(settings, "wa_business_number", "+910000000000")
    monkeypatch.setattr(pool, "dialect", "postgres")
    monkeypatch.setattr(
        auto_mod,
        "persist_env_updates",
        lambda updates, **kw: persist_env_updates(updates, env_files=[env_file], **kw),
    )

    async def _fake_get_session(self, session_id: str):
        return {"id": session_id, "name": "smartlead", "status": "ready", "phone": "919211210387"}

    monkeypatch.setattr(OpenWAClient, "get_session", _fake_get_session)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        res = client.get("/automation/agent-status", headers=headers)
        assert res.status_code == 200
        assert res.json()["wa_business_number"] == "+919211210387"

    assert settings.wa_business_number == "+919211210387"
    assert "WA_BUSINESS_NUMBER=+919211210387" in env_file.read_text(encoding="utf-8")


def test_openwa_n8n_workflow_json_valid_and_secret_free():
    wf_path = Path(__file__).resolve().parents[1] / "automation" / "openwa_lead_qualification.json"
    raw = wf_path.read_text(encoding="utf-8")
    assert "owa_k1_" not in raw
    data = json.loads(raw)
    nodes = data.get("nodes") or []
    names = {n["name"] for n in nodes}
    assert len(nodes) >= 10
    for src, outputs in (data.get("connections") or {}).items():
        assert src in names, f"Missing source node {src}"
        for branch in outputs.get("main", []):
            for edge in branch:
                assert edge["node"] in names, f"Missing target node {edge['node']}"


def test_lid_not_mangled_and_best_customer_name_rules():
    from app.services.openwa_sync import choose_best_customer_name, is_phone_like_name
    from app.workers.history_import import _canonical_phone

    assert _canonical_phone("125950385774638@lid") == "125950385774638@lid"
    assert _canonical_phone("919891773680@c.us") == "+919891773680"
    assert is_phone_like_name("+91 98917 73680", "+919891773680") is True
    assert is_phone_like_name("+125950385774638") is True
    assert is_phone_like_name("Bhargava Sood (Oppo)", "+919891773680") is False

    # Skips phone-formatted `name` and rejects owner pushName; picks customer's pushName
    assert (
        choose_best_customer_name(
            "+91 98917 73680",
            None,
            "Bhargava Sood (Oppo)",
            phone="+919891773680",
            owner_names=("Bhargava sood",),
        )
        == "Bhargava Sood (Oppo)"
    )
    assert (
        choose_best_customer_name(
            "Bhargava sood",
            phone="+919891773680",
            owner_names=("Bhargava sood",),
        )
        is None
    )


def test_openwa_webhook_resolves_lid_ignores_owner_name_and_rehomes_legacy(tmp_path, monkeypatch):
    from app.db import pool
    from app.services.openwa_sync import clear_openwa_identity_caches
    from app.workers.message_worker import _process_route_event

    clear_openwa_identity_caches()
    db_file = tmp_path / "openwa_lid_fix.db"
    secret = "openwa_lid_secret_123"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "openwa_api_key", "owa_k1_mock_key")
    monkeypatch.setattr(settings, "openwa_session_id", "sess-lid")
    monkeypatch.setattr(settings, "openwa_webhook_secret", secret)
    monkeypatch.setattr(settings, "single_user_lock_enabled", False)
    monkeypatch.setattr(settings, "target_lead_phone", "")
    monkeypatch.setattr(settings, "target_lead_name", "")
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def _fake_req(self, method: str, path: str, **kwargs):
        if path == "/sessions/sess-lid":
            return {"id": "sess-lid", "phone": "919211210387", "pushName": "Bhargava sood"}
        if path == "/sessions/sess-lid/contacts/125950385774638%40lid":
            return {
                "id": "919891773680@c.us",
                "name": "+91 98917 73680",
                "pushName": "Bhargava Sood (Oppo)",
                "number": "919891773680",
            }
        return {}

    monkeypatch.setattr(OpenWAClient, "_request_with_retry", _fake_req)

    echo_lid = {
        "event": "message.sent",
        "sessionId": "sess-lid",
        "data": {
            "id": "true_125950385774638@lid_ABC123",
            "chatId": "125950385774638@lid",
            "from": "919211210387@c.us",
            "to": "125950385774638@lid",
            "body": "Query raised about the enquiry of the shirt?",
            "type": "text",
            "timestamp": 1798867132,
            "fromMe": True,
            "isGroup": False,
            "contact": {"pushName": "Bhargava sood"},
        },
    }

    with TestClient(app) as client:
        # Simulate pre-existing legacy fake LID contact & message from earlier run
        conn = sqlite3.connect(db_file)
        conn.execute(
            "INSERT INTO contacts (id, phone, name) VALUES ('legacy-1', '+125950385774638', NULL)"
        )
        conn.execute(
            "INSERT INTO messages (id, wamid, contact_id, direction, source, body, raw_type) "
            "VALUES ('m-old', 'true_125950385774638@lid_OLD1', 'legacy-1', 'outbound', 'echo', 'Hello sir', 'text')"
        )
        conn.commit()
        conn.close()

        raw = json.dumps(echo_lid).encode("utf-8")
        resp = client.post(
            f"/webhooks/openwa?secret={secret}",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 200
        assert resp.json()["events_queued"] == 1

    async def _run_job():
        await pool.open()
        try:
            async with pool.connection() as pconn:
                async with pconn.cursor() as cur:
                    await cur.execute("SELECT payload FROM jobs WHERE type = 'route_event'")
                    rows = await cur.fetchall()
                for row in rows:
                    pl = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
                    await _process_route_event(pconn, pl)
                await pconn.commit()
        finally:
            await pool.close()

    asyncio.run(_run_job())

    conn = sqlite3.connect(db_file)
    contacts = conn.execute("SELECT phone, name FROM contacts").fetchall()
    msgs = conn.execute(
        "SELECT m.wamid, c.phone FROM messages m JOIN contacts c ON c.id = m.contact_id "
        "WHERE m.wamid LIKE 'true_125950385774638@lid_%'"
    ).fetchall()
    conn.close()
    assert ("+919891773680", "Bhargava Sood (Oppo)") in contacts
    assert all("125950385774638" not in p for p, _ in contacts)
    assert all("Bhargava sood" != (n or "") for _, n in contacts)
    assert len(msgs) == 2
    assert all(ph == "+919891773680" for _, ph in msgs)


def test_openwa_catchup_sync_handles_individual_kind_and_missed_incoming(tmp_path, monkeypatch):
    from app.db import pool
    from app.services.openwa_sync import clear_openwa_identity_caches

    clear_openwa_identity_caches()
    db_file = tmp_path / "openwa_individual_catchup.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "openwa_api_key", "owa_k1_catchup")
    monkeypatch.setattr(settings, "openwa_session_id", "sess-catchup")
    monkeypatch.setattr(settings, "excel_sync_enabled", False)
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def _fake_list_chats(self, session_id: str, limit: int = 100, offset: int = 0):
        return [
            {
                "id": "243683576258652@lid",
                "name": "+91 870 968 0628",
                "isGroup": False,
                "kind": "individual",
                "timestamp": 1798864387,
                "unreadCount": 2,
            },
            {
                "id": "123249002283160@lid",
                "name": "+91 92112 10387",
                "isGroup": False,
                "kind": "individual",
                "timestamp": 1798865000,
                "unreadCount": 0,
            },
        ]

    async def _fake_history(self, session_id: str, chat_id: str, limit: int = 50):
        assert chat_id == "243683576258652@lid"
        return [
            {
                "id": "false_243683576258652@lid_MSG1",
                "body": "Want 50 wedding boxes by Friday",
                "type": "text",
                "timestamp": 1798864334,
                "fromMe": False,
            },
            {
                "id": "false_243683576258652@lid_MSG2",
                "body": "",
                "type": "image",
                "timestamp": 1798864387,
                "fromMe": False,
            },
        ]

    async def _fake_req(self, method: str, path: str, **kwargs):
        if method == "POST" and path == "/webhooks/delivery-failures/redrive":
            return {"redriven": 0}
        if path == "/sessions/sess-catchup":
            return {"id": "sess-catchup", "phone": "919211210387", "pushName": "Bhargava sood"}
        if path == "/sessions/sess-catchup/contacts/243683576258652%40lid":
            return {
                "id": "918709680628@c.us",
                "name": "Shweta",
                "pushName": "Shweta✨",
                "number": "918709680628",
            }
        if path == "/sessions/sess-catchup/contacts/123249002283160%40lid":
            return {
                "id": "919211210387@c.us",
                "name": "+91 92112 10387",
                "pushName": "Bhargava sood",
                "number": "919211210387",
            }
        return {}

    monkeypatch.setattr(OpenWAClient, "list_chats", _fake_list_chats)
    monkeypatch.setattr(OpenWAClient, "get_chat_history", _fake_history)
    monkeypatch.setattr(OpenWAClient, "_request_with_retry", _fake_req)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        res = client.post("/automation/sync-openwa-inbox", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["messages_inserted"] == 2

        inbox = client.get("/chats/messages/inbox?limit=50", headers=headers)
        assert inbox.status_code == 200
        all_items = inbox.json()["items"]
        items = [i for i in all_items if i["phone_number"] == "+918709680628"]
        assert len(items) == 2
        assert all(i["customer_name"] == "Shweta" for i in items)
        assert {i["body"] for i in items} == {"Want 50 wedding boxes by Friday", "[Image]"}
        assert all("243683576258652" not in i["phone_number"] for i in all_items)
        assert all(i["phone_number"] != "+919211210387" for i in items)


def test_openwa_pairing_code_handles_ready_and_spaced_phone(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "openwa_pairing_edge.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "openwa_api_key", "owa_k1_pair_edge")
    monkeypatch.setattr(settings, "openwa_session_id", "sess-ready")
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def _fake_req_ready(self, method: str, path: str, **kwargs):
        if path == "/sessions/sess-ready":
            return {"id": "sess-ready", "status": "ready", "phone": "919211210387@c.us"}
        return {}

    monkeypatch.setattr(OpenWAClient, "_request_with_retry", _fake_req_ready)
    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        r_ready = client.post(
            "/automation/openwa-pairing-code",
            headers=headers,
            json={"phone_number": "+91 9211210387"},
        )
        assert r_ready.status_code == 200
        assert r_ready.json()["status"] == "already_ready"
        assert r_ready.json()["phone"] == "+919211210387"

        r_short = client.post(
            "/automation/openwa-pairing-code",
            headers=headers,
            json={"phone_number": "+--123--"},
        )
        assert r_short.status_code == 400
