import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.auth import create_access_token
from app.config import settings
from app.main import app
from app.services.whapi import WhapiClient, extract_phone_from_whapi, normalize_whapi_recipient


def test_whapi_phone_helpers():
    assert normalize_whapi_recipient("+91 98765-43210") == "919876543210@s.whatsapp.net"
    assert normalize_whapi_recipient("919876543210@s.whatsapp.net") == "919876543210@s.whatsapp.net"
    assert normalize_whapi_recipient("120363000000@g.us") == "120363000000@g.us"
    assert extract_phone_from_whapi("919876543210@s.whatsapp.net") == "+919876543210"
    assert extract_phone_from_whapi("919876543210") == "+919876543210"


def test_whapi_webhook_inbound_echo_group_and_secret(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "whapi_webhook_test.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "whapi_webhook_secret", "whapi_secret_123")
    monkeypatch.setattr(settings, "single_user_lock_enabled", False)
    monkeypatch.setattr(settings, "target_lead_phone", "")
    monkeypatch.setattr(settings, "target_lead_name", "")
    monkeypatch.setattr(pool, "dialect", "postgres")

    payload = {
        "messages": [
            {
                "id": "whmsg_in_1",
                "from_me": False,
                "type": "text",
                "chat_id": "919811112222@s.whatsapp.net",
                "from": "919811112222",
                "from_name": "Aarav",
                "timestamp": 1735689600,
                "text": {"body": "Hi, please send price for 40 custom hampers for 14 Feb!"},
            },
            {
                "id": "whmsg_echo_1",
                "from_me": True,
                "type": "text",
                "chat_id": "919811112222@s.whatsapp.net",
                "timestamp": 1735689660,
                "text": {"body": "Hi Aarav, sharing options shortly."},
            },
            {
                "id": "whmsg_grp_1",
                "from_me": False,
                "type": "text",
                "chat_id": "120363000000@g.us",
                "from": "919800009999",
                "text": {"body": "Ignore group message"},
            },
        ]
    }

    with TestClient(app) as client:
        bad = client.post("/webhooks/whapi", json=payload, headers={"X-Whapi-Secret": "wrong"})
        assert bad.status_code == 401

        ok = client.post("/webhooks/whapi", json=payload, headers={"X-Whapi-Secret": "whapi_secret_123"})
        assert ok.status_code == 200
        body = ok.json()
        assert body["status"] == "ok"
        assert body["events_queued"] == 2
        assert body["ignored_groups"] == 1


def test_connect_whapi_and_roundtrip_sqlite(tmp_path, monkeypatch):
    from app.api import automation as auto_mod
    from app.db import pool
    from app.services.env_sync import persist_env_updates

    db_file = tmp_path / "whapi_roundtrip.db"
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "whapi_api_token", "")
    monkeypatch.setattr(settings, "whatsapp_provider", "auto")
    monkeypatch.setattr(pool, "dialect", "postgres")
    monkeypatch.setattr(
        auto_mod,
        "persist_env_updates",
        lambda updates, **kw: persist_env_updates(updates, env_files=[env_file], **kw),
    )

    async def _fake_health(self):
        return {"status": {"text": "AUTH"}, "user": {"id": "919800001111@s.whatsapp.net"}}

    async def _fake_register(self, webhook_url: str):
        assert webhook_url == "https://bot.omission.in/webhook/whapi-lead-qualifier"
        return {"url": webhook_url, "already_existed": False}

    monkeypatch.setattr(WhapiClient, "get_health", _fake_health)
    monkeypatch.setattr(WhapiClient, "register_webhook_endpoint", _fake_register)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        conn_res = client.post(
            "/automation/connect-whapi",
            headers=headers,
            json={
                "whapi_api_token": "whapi_live_token_abc",
                "public_base_url": "https://bot.omission.in",
                "webhook_route": "n8n",
                "google_sheet_id": "sheet_xyz_123",
            },
        )
        assert conn_res.status_code == 200
        conn_body = conn_res.json()
        assert conn_body["status"] == "connected"
        assert conn_body["wa_business_number"] == "+919800001111"
        assert conn_body["webhook_url"] == "https://bot.omission.in/webhook/whapi-lead-qualifier"

        written = env_file.read_text(encoding="utf-8")
        assert "WHAPI_API_TOKEN=whapi_live_token_abc" in written
        assert "WHATSAPP_PROVIDER=whapi" in written
        assert "GOOGLE_SHEET_ID=sheet_xyz_123" in written

        rt = client.post(
            "/automation/test-webhook-roundtrip",
            headers=headers,
            json={
                "provider": "whapi",
                "phone": "+919855554444",
                "name": "Meera",
                "text": "Hi! Want to order 30 custom hampers for 20 Feb. How to pay via UPI?",
            },
        )
        assert rt.status_code == 200
        rt_body = rt.json()
        assert rt_body["provider"] == "whapi"
        assert rt_body["worker_jobs_completed"] >= 2
        assert rt_body["lead"]["score"] == "Hot"

        st_res = client.get("/automation/agent-status", headers=headers)
        assert st_res.status_code == 200
        assert st_res.json()["whapi_configured"] is True
        assert st_res.json()["active_whatsapp_provider"] == "whapi"


def test_whapi_client_demo_send_and_register_http(monkeypatch):
    monkeypatch.setattr(settings, "local_demo_mode", True)
    client = WhapiClient(api_token="")

    import asyncio

    demo_out = asyncio.run(client.send_text("+919811112222", "Hello!", external_id="t1"))
    assert demo_out["demo"] is True
    assert demo_out["status"] == "sent"

    seen_requests: list[tuple[str, str, dict | None]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_requests.append((request.method, str(request.url), body))
        if request.method == "GET" and request.url.path == "/settings":
            return httpx.Response(200, json={"webhooks": []})
        if request.method == "PATCH" and request.url.path == "/settings":
            return httpx.Response(200, json={"webhooks": (body or {}).get("webhooks", [])})
        if request.method == "POST" and request.url.path == "/messages/text":
            return httpx.Response(200, json={"sent": True, "message": {"id": "wh_out_99"}})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    orig_async_client = httpx.AsyncClient

    class _MockAsyncClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)
    live_client = WhapiClient(api_token="tok_live", base_url="https://gate.whapi.cloud")
    reg = asyncio.run(live_client.register_webhook_endpoint("https://example.com/webhook/whapi"))
    assert reg["already_existed"] is False
    sent = asyncio.run(live_client.send_text("+919811112222", "Test reply"))
    assert sent["wamid"] == "wh_out_99"
    monkeypatch.setattr(httpx, "AsyncClient", orig_async_client)
    assert any(r[0] == "PATCH" and r[1].endswith("/settings") for r in seen_requests)
    assert any(r[0] == "POST" and r[1].endswith("/messages/text") for r in seen_requests)


def test_github_derived_n8n_workflows_valid():
    root = Path(__file__).resolve().parents[1] / "automation"
    expected_files = [
        "whapi_lead_qualification.json",
        "whapi_sheets_crm_sync.json",
        "whapi_faq_and_order_tracker.json",
    ]
    for fname in expected_files:
        data = json.loads((root / fname).read_text(encoding="utf-8"))
        nodes = data.get("nodes") or []
        names = {n["name"] for n in nodes}
        assert len(nodes) >= 3
        for src, outputs in (data.get("connections") or {}).items():
            assert src in names, f"Missing source node {src} in {fname}"
            for branch in outputs.get("main", []):
                for edge in branch:
                    assert edge["node"] in names, f"Missing target node {edge['node']} in {fname}"


def test_fetch_whapi_history_and_txt_export_persist_to_db(tmp_path, monkeypatch):
    import sqlite3

    from app.db import pool

    db_file = tmp_path / "whapi_fetch_test.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "whapi_api_token", "whapi_tok_fetch")
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def _fake_list_chats(self, count: int = 100, offset: int = 0):
        return [
            {"id": "919877700011@s.whatsapp.net", "name": "Devika", "type": "contact"},
            {"id": "120363000999@g.us", "name": "Family Group", "type": "group"},
        ]

    async def _fake_list_msgs(self, chat_id: str, count: int = 100, offset: int = 0):
        assert chat_id == "919877700011@s.whatsapp.net"
        return [
            {
                "id": "wh_hist_1",
                "from_me": False,
                "type": "text",
                "chat_id": chat_id,
                "from_name": "Devika",
                "timestamp": 1735689600,
                "text": {"body": "Hi! Need price and bulk quote for 40 custom hampers for 25 Feb."},
            },
            {
                "id": "wh_hist_2",
                "from_me": True,
                "type": "text",
                "chat_id": chat_id,
                "timestamp": 1735689700,
                "text": {"body": "Hi Devika! Sharing custom hamper pricing shortly."},
            },
        ]

    monkeypatch.setattr(WhapiClient, "list_chats", _fake_list_chats)
    monkeypatch.setattr(WhapiClient, "list_chat_messages", _fake_list_msgs)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        res1 = client.post(
            "/automation/fetch-whapi-history",
            headers=headers,
            json={"chat_limit": 5, "messages_per_chat": 20, "analyze": True},
        )
        assert res1.status_code == 200
        b1 = res1.json()
        assert b1["chats_scanned"] == 1
        assert b1["messages_fetched"] == 2
        assert b1["messages_inserted"] == 2
        assert b1["contacts_updated"] == 1

        # Re-fetching the same messages deduplicates cleanly
        res2 = client.post(
            "/automation/fetch-whapi-history",
            headers=headers,
            json={"chat_limit": 5, "messages_per_chat": 20, "analyze": True},
        )
        assert res2.status_code == 200
        assert res2.json()["messages_inserted"] == 0

        # WhatsApp .txt export also persists into DB & excel_message_sync
        txt_res = client.post(
            "/chats/import-export",
            headers=headers,
            json={
                "contact_phone": "+919877700022",
                "contact_name": "Karan",
                "owner_name": "O-Mission Crafting",
                "export_text": (
                    "29/12/2026, 10:15 am - Karan: Hi! Want to order 30 boxes for 10 Mar, send UPI.\n"
                    "29/12/2026, 10:17 am - O-Mission Crafting: Sure Karan, sharing details."
                ),
                "analyze": True,
            },
        )
        assert txt_res.status_code == 200
        tb = txt_res.json()
        assert tb["messages_imported"] == 2
        assert tb["score"] == "Hot"

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE source = 'history'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE source = 'export'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM excel_message_sync WHERE status = 'pending'").fetchone()[0] == 4
    devika_score = conn.execute(
        "SELECT l.score FROM leads l JOIN contacts c ON c.id = l.contact_id WHERE c.phone = '+919877700011'"
    ).fetchone()[0]
    assert devika_score == "Hot"
    conn.close()
