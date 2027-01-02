import hashlib
import hmac
import json
import time
from contextlib import asynccontextmanager

from fastapi.testclient import TestClient

from app.auth import create_access_token, hash_password
from app.config import settings
from app.main import app


class _FakeCursor:
    def __init__(self, executed: list):
        self.executed = executed
        self.rowcount = 1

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


def test_meta_webhook_handshake_and_ingest(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_verify_token", "meta_verify_tok")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "meta_secret_abc")

    executed: list = []

    @asynccontextmanager
    async def _fake_conn():
        yield _FakeConn(executed)

    from app.api import webhooks as wh_mod

    monkeypatch.setattr(wh_mod.pool, "connection", _fake_conn)

    payload = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"wa_id": "919800001234", "profile": {"name": "Meta Lead"}}],
                                "messages": [
                                    {
                                        "id": "wamid.meta.1",
                                        "from": "919800001234",
                                        "timestamp": "1767000000",
                                        "type": "text",
                                        "text": {"body": "Price for 20 gift boxes?"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
    ).encode("utf-8")

    with TestClient(app) as client:
        ok_verify = client.get(
            "/webhooks/whatsapp",
            params={"hub.mode": "subscribe", "hub.verify_token": "meta_verify_tok", "hub.challenge": "999"},
        )
        assert ok_verify.status_code == 200
        assert ok_verify.text == "999"

        bad_verify = client.get(
            "/webhooks/whatsapp",
            params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "999"},
        )
        assert bad_verify.status_code == 403

        bad_sig = client.post(
            "/webhooks/whatsapp",
            content=payload,
            headers={"X-Hub-Signature-256": "sha256=bad"},
        )
        assert bad_sig.status_code == 401

        good_sig = "sha256=" + hmac.new(b"meta_secret_abc", payload, hashlib.sha256).hexdigest()
        ok_post = client.post(
            "/webhooks/whatsapp",
            content=payload,
            headers={"X-Hub-Signature-256": good_sig},
        )
        assert ok_post.status_code == 200
        assert ok_post.json()["events_queued"] == 1


def test_import_whatsapp_export_endpoint(monkeypatch):
    executed: list = []

    class _ImportCursor(_FakeCursor):
        async def fetchone(self):
            return {"id": "11111111-1111-1111-1111-111111111111"}

    class _ImportConn(_FakeConn):
        def cursor(self):
            return _ImportCursor(self.executed)

    @asynccontextmanager
    async def _fake_conn():
        yield _ImportConn(executed)

    from app.api import chats as chats_mod

    monkeypatch.setattr(chats_mod.pool, "connection", _fake_conn)
    monkeypatch.setattr(settings, "gemini_api_key", "")

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        resp = client.post(
            "/chats/import-export",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "contact_phone": "+919800004444",
                "contact_name": "Kavita",
                "owner_name": "O-Mission Crafting",
                "export_text": "29/12/2026, 10:15 am - Kavita: Price for 30 custom hampers?\n29/12/2026, 10:17 am - O-Mission Crafting: Sharing shortly!",
                "analyze": True,
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "imported"
    assert body["messages_parsed"] == 2
    assert body["score"] == "Warm"


def test_env_sync_upsert_and_reload(tmp_path, monkeypatch):
    from app.services.env_sync import persist_env_updates, upsert_env_file

    env_file = tmp_path / ".env"
    env_file.write_text("# Keep comment\nOWNER_EMAIL=owner@omission.in\nYCLOUD_API_KEY=old\n", encoding="utf-8")

    monkeypatch.setattr(settings, "ycloud_api_key", "")
    monkeypatch.setattr(settings, "wa_business_number", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")

    written = persist_env_updates(
        {
            "YCLOUD_API_KEY": "yc_live_123456\n",
            "WA_BUSINESS_NUMBER": "+919800001122",
            "GEMINI_API_KEY": "gem_key_abc",
        },
        env_files=[env_file],
    )
    assert str(env_file) in written
    text = env_file.read_text(encoding="utf-8")
    assert "# Keep comment" in text
    assert "OWNER_EMAIL=owner@omission.in" in text
    assert "YCLOUD_API_KEY=yc_live_123456" in text
    assert "WA_BUSINESS_NUMBER=+919800001122" in text
    assert settings.ycloud_api_key == "yc_live_123456"
    assert settings.wa_business_number == "+919800001122"
    assert settings.gemini_api_key == "gem_key_abc"

    upsert_env_file(env_file, {"WA_BUSINESS_NUMBER": "+919800009999"})
    assert "WA_BUSINESS_NUMBER=+919800009999" in env_file.read_text(encoding="utf-8")


def test_agent_status_endpoint(monkeypatch):
    class _StatusCursor(_FakeCursor):
        def __init__(self, executed: list):
            super().__init__(executed)
            self._last_sql = ""

        async def execute(self, sql, params=None):
            self._last_sql = sql.lower()
            await super().execute(sql, params)

        async def fetchone(self):
            if "from events" in self._last_sql:
                return {"cnt": 4, "last_received_at": "2026-12-30T00:00:00Z"}
            if "from leads" in self._last_sql:
                return {"cnt": 3}
            return {"value": {"mode": "observe", "observe_only_mode": True, "auto_send_enabled": False}}

        async def fetchall(self):
            if "from jobs group by status" in self._last_sql:
                return [{"status": "done", "cnt": 5}, {"status": "pending", "cnt": 1}]
            if "from messages" in self._last_sql and "group by" in self._last_sql:
                return [{"source": "live", "cnt": 7}, {"source": "echo", "cnt": 2}]
            if "from events order by" in self._last_sql:
                return [{"id": "evt_1", "type": "whatsapp.inbound_message.received", "received_at": "2026-12-30T00:00:00Z"}]
            return []

    class _StatusConn(_FakeConn):
        def cursor(self):
            return _StatusCursor(self.executed)

    @asynccontextmanager
    async def _fake_conn():
        yield _StatusConn([])

    from app.api import automation as auto_mod

    monkeypatch.setattr(auto_mod.pool, "connection", _fake_conn)
    monkeypatch.setattr(settings, "ycloud_api_key", "yc_key_test")
    monkeypatch.setattr(settings, "wa_business_number", "+919800001111")
    monkeypatch.setattr(settings, "ycloud_webhook_secret", "whsec_test")

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        resp = client.get("/automation/agent-status", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ycloud_configured"] is True
    assert body["ycloud_webhook_configured"] is True
    assert body["total_events_received"] == 4
    assert body["jobs"]["done"] == 5
    assert body["jobs"]["pending"] == 1
    assert body["messages_by_source"]["live"] == 7
    assert body["messages_by_source"]["total"] == 9
    assert body["total_leads"] == 3


def test_connect_ycloud_agent_endpoint(tmp_path, monkeypatch):
    from app.api import automation as auto_mod
    from app.services.env_sync import persist_env_updates
    from app.services.ycloud import REQUIRED_COEXISTENCE_EVENTS, YCloudClient

    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "ycloud_api_key", "")
    monkeypatch.setattr(settings, "ycloud_webhook_secret", "")
    monkeypatch.setattr(settings, "wa_business_number", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")

    async def _fake_list_phones(self):
        assert self.api_key == "yc_live_secret_key"
        return [{"phoneNumber": "+919811112222", "status": "CONNECTED"}]

    async def _fake_register_webhook(self, webhook_url, description=""):
        assert webhook_url == "https://bot.omission.in/webhooks/ycloud"
        return {
            "id": "wh_auto_101",
            "url": webhook_url,
            "secret": "whsec_auto_created",
            "enabledEvents": list(REQUIRED_COEXISTENCE_EVENTS),
            "already_existed": False,
        }

    async def _fake_health(url):
        return url == "https://bot.omission.in"

    monkeypatch.setattr(YCloudClient, "list_phone_numbers", _fake_list_phones)
    monkeypatch.setattr(YCloudClient, "register_webhook_endpoint", _fake_register_webhook)
    monkeypatch.setattr(auto_mod, "_check_public_health", _fake_health)
    monkeypatch.setattr(
        auto_mod,
        "persist_env_updates",
        lambda updates: persist_env_updates(updates, env_files=[env_file]),
    )

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        bad = client.post(
            "/automation/connect-ycloud",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "ycloud_api_key": "yc_live_secret_key",
                "public_base_url": "http://insecure.local",
            },
        )
        assert bad.status_code == 422

        ok = client.post(
            "/automation/connect-ycloud",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "ycloud_api_key": "yc_live_secret_key",
                "public_base_url": "https://bot.omission.in/",
                "gemini_api_key": "gem_test_999",
            },
        )
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "connected"
    assert body["wa_business_number"] == "+919811112222"
    assert body["webhook_endpoint_id"] == "wh_auto_101"
    assert body["webhook_secret_saved"] is True
    assert body["public_health_reachable"] is True
    assert set(REQUIRED_COEXISTENCE_EVENTS).issubset(set(body["webhook_events"]))

    written = env_file.read_text(encoding="utf-8")
    assert "YCLOUD_API_KEY=yc_live_secret_key" in written
    assert "YCLOUD_WEBHOOK_SECRET=whsec_auto_created" in written
    assert "WA_BUSINESS_NUMBER=+919811112222" in written
    assert "GEMINI_API_KEY=gem_test_999" in written


def test_configure_meta_endpoint(tmp_path, monkeypatch):
    from app.api import automation as auto_mod
    from app.services.env_sync import persist_env_updates

    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "whatsapp_verify_token", "")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")
    monkeypatch.setattr(
        auto_mod,
        "persist_env_updates",
        lambda updates: persist_env_updates(updates, env_files=[env_file]),
    )

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        resp = client.post(
            "/automation/configure-meta",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "verify_token": "omission_verify_77",
                "app_secret": "meta_secret_8899",
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "configured"
    assert body["meta_verify_configured"] is True
    assert body["meta_secret_configured"] is True
    assert "WHATSAPP_VERIFY_TOKEN=omission_verify_77" in env_file.read_text(encoding="utf-8")


def test_webhook_roundtrip_self_test_real_sqlite(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "roundtrip_test.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "ycloud_webhook_secret", "whsec_roundtrip_ok")
    monkeypatch.setattr(pool, "dialect", "postgres")

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        resp = client.post(
            "/automation/test-webhook-roundtrip",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "phone": "+919876501234",
                "name": "Meera Nair",
                "text": "Urgent! Need price for 60 wedding boxes by next Friday.",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "verified"
        assert body["signature_verified"] is True
        assert body["worker_jobs_completed"] >= 2
        assert body["lead"]["phone"] == "+919876501234"
        assert body["lead"]["score"] in ("Hot", "Warm", "Cold")
        assert body["lead"]["message_count"] >= 1

        chats = client.get("/chats", headers={"Authorization": f"Bearer {token}"})
        assert chats.status_code == 200
        assert any(c["phone"] == "+919876501234" for c in chats.json()["items"])


def test_meta_coexistence_echo_history_state_sync_webhook(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "meta_coex_test.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "meta_coex_secret")
    monkeypatch.setattr(settings, "wa_business_number", "+919800000000")
    monkeypatch.setattr(pool, "dialect", "postgres")

    payload = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "smb_app_state_sync",
                            "value": {
                                "state_sync": [
                                    {
                                        "type": "contact",
                                        "action": "add",
                                        "contact": {"full_name": "Tara Singh", "phone_number": "919844445555"},
                                    }
                                ]
                            },
                        },
                        {
                            "field": "smb_message_echoes",
                            "value": {
                                "metadata": {"display_phone_number": "919800000000"},
                                "smb_message_echoes": [
                                    {
                                        "from": "919800000000",
                                        "to": "919844445555",
                                        "id": "wamid.coex.echo1",
                                        "timestamp": "1767000300",
                                        "type": "text",
                                        "text": {"body": "Replied from WhatsApp Business mobile app"},
                                    }
                                ],
                            },
                        },
                        {
                            "field": "history",
                            "value": {
                                "metadata": {"display_phone_number": "919800000000"},
                                "history": [
                                    {
                                        "threads": [
                                            {
                                                "id": "919844445555",
                                                "messages": [
                                                    {
                                                        "from": "919844445555",
                                                        "to": "919800000000",
                                                        "id": "wamid.coex.hist_in",
                                                        "timestamp": "1766900100",
                                                        "type": "text",
                                                        "text": {"body": "Hi, earlier pricing question"},
                                                    },
                                                    {
                                                        "from": "919800000000",
                                                        "to": "919844445555",
                                                        "id": "wamid.coex.hist_out",
                                                        "timestamp": "1766900200",
                                                        "type": "text",
                                                        "text": {"body": "Sent details earlier"},
                                                    },
                                                ],
                                            }
                                        ]
                                    }
                                ],
                            },
                        },
                    ]
                }
            ]
        }
    ).encode("utf-8")
    sig = "sha256=" + hmac.new(b"meta_coex_secret", payload, hashlib.sha256).hexdigest()

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        res = client.post(
            "/webhooks/whatsapp",
            content=payload,
            headers={"X-Hub-Signature-256": sig},
        )
        assert res.status_code == 200
        assert res.json()["events_queued"] == 3

        # Drain queued worker jobs cleanly via existing roundtrip test helper
        from app.api.automation import _claim_and_run_pending_jobs
        import asyncio

        async def _drain():
            async with pool.connection() as conn:
                ran = await _claim_and_run_pending_jobs(conn, limit=10)
                await conn.commit()
                return ran

        assert asyncio.run(_drain()) >= 3

        chats = client.get("/chats", headers={"Authorization": f"Bearer {token}"}).json()["items"]
        tara = next(c for c in chats if c["phone"] == "+919844445555")
        assert tara["name"] == "Tara Singh"
        msgs = client.get(f"/chats/{tara['id']}/messages", headers={"Authorization": f"Bearer {token}"}).json()["messages"]
        assert [m["direction"] for m in msgs] == ["inbound", "outbound", "outbound"]
        assert [m["source"] for m in msgs] == ["history", "history", "echo"]


def test_configure_single_user_pipeline_endpoint(tmp_path, monkeypatch):
    from app.api import automation as auto_mod
    from app.services.env_sync import persist_env_updates

    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "single_user_lock_enabled", False)
    monkeypatch.setattr(settings, "target_lead_phone", "")
    monkeypatch.setattr(settings, "target_lead_name", "")
    monkeypatch.setattr(settings, "manual_chat_only", True)
    monkeypatch.setattr(settings, "analysis_debounce_seconds", 30)
    monkeypatch.setattr(
        auto_mod,
        "persist_env_updates",
        lambda updates, allow_empty_keys=(): persist_env_updates(
            updates, env_files=[env_file], allow_empty_keys=allow_empty_keys
        ),
    )

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        resp = client.post(
            "/automation/configure-single-user",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "single_user_lock_enabled": True,
                "target_lead_phone": "+919800001234",
                "target_lead_name": "Priya",
                "manual_chat_only": True,
                "analysis_debounce_seconds": 45,
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["single_user_lock_enabled"] is True
    assert body["target_lead_phone"] == "+919800001234"
    assert body["analysis_debounce_seconds"] == 45
    written = env_file.read_text(encoding="utf-8")
    assert "SINGLE_USER_LOCK_ENABLED=true" in written
    assert "TARGET_LEAD_PHONE=+919800001234" in written
    assert "ANALYSIS_DEBOUNCE_SECONDS=45" in written


def test_freemodel_workflow_native_and_cloud_endpoints(tmp_path, monkeypatch):
    from app.api import freemodel as fm_api
    from app.db import pool
    from app.services import freemodel as fm_svc
    from app.services.env_sync import persist_env_updates

    db_file = tmp_path / "freemodel_test.db"
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "freemodel_execution_mode", "native")
    monkeypatch.setattr(settings, "freemodel_api_key", "")
    monkeypatch.setattr(pool, "dialect", "postgres")
    monkeypatch.setattr(
        fm_api,
        "persist_env_updates",
        lambda updates: persist_env_updates(updates, env_files=[env_file]),
    )

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        # 1. Fixed blueprint export verifies repaired n19 SQL & n20/n22 UUID references
        exp = client.get("/freemodel/fixed-export", headers={"Authorization": f"Bearer {token}"})
        assert exp.status_code == 200
        nodes = {n["id"]: n for n in exp.json()["graph"]["nodes"]}
        assert "RETURNING contact_id" in nodes["n19"]["values"]["query"]
        assert "CREATE ROLE" not in nodes["n19"]["values"]["query"]
        assert "steps.n19.message_id" in nodes["n20"]["values"]["code"]
        assert "steps.n19.message_id" in nodes["n22"]["values"]["code"]

        # 2. Run native Pipeline A (n1 -> n7 approval)
        r1 = client.post(
            "/freemodel/run",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "from": "+919876543210",
                "name": "Neha",
                "text": "Hi! Urgent order for 50 boxes, please send price!",
            },
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["score"] == "Hot"
        assert body1["hot_alert_triggered"] is True
        assert body1["waiting_approval"] is True
        draft_id = body1["draft_id"]

        # 3. Pipeline B digest lists Neha waiting for answer
        dig = client.post(
            "/freemodel/daily-digest",
            headers={"Authorization": f"Bearer {token}"},
            json={"older_than_hours": 0},
        )
        assert dig.status_code == 200
        assert any(item["Phone"] == "+919876543210" for item in dig.json()["items"])

        # 4. Approve branch (n7.o0 -> n8 -> n9 -> n20 -> n21)
        app_res = client.post(
            f"/freemodel/approve/{draft_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"edited_text": "Hi Neha! Sharing custom 50-box quote shortly."},
        )
        assert app_res.status_code == 200
        assert app_res.json()["status"] == "sent"
        assert app_res.json()["branch"] == "n7.o0"

        # 5. Reject branch test (n7.o1 -> n17 -> n22 -> n23)
        r2 = client.post(
            "/freemodel/webhook",
            headers={"Authorization": f"Bearer {token}"},
            json={"from": "+919811110000", "name": "Ritu", "text": "Just browsing catalog"},
        )
        assert r2.status_code == 200
        rej_res = client.post(
            f"/freemodel/reject/{r2.json()['draft_id']}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert rej_res.status_code == 200
        assert rej_res.json()["status"] == "rejected"
        assert rej_res.json()["branch"] == "n7.o1"

        # 6. Configure Cloud mode & verify Cloud API forwarding (mocked HTTP)
        cfg = client.post(
            "/freemodel/configure",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "execution_mode": "cloud",
                "workflow_id": "w0my9y5851b07p4pul",
                "base_url": "https://hooks.freemodel.in/v1",
                "api_key": "fm_live_test_key",
            },
        )
        assert cfg.status_code == 200
        assert "FREEMODEL_API_KEY=fm_live_test_key" in env_file.read_text(encoding="utf-8")

        async def _fake_cloud(**kwargs):
            assert kwargs["from_phone"] == "+919822223333"
            return {"runId": "run_fm_99", "status": "completed"}

        monkeypatch.setattr(fm_svc, "trigger_cloud_workflow", _fake_cloud)
        rc = client.post(
            "/freemodel/run",
            headers={"Authorization": f"Bearer {token}"},
            json={"from": "+919822223333", "name": "Arun", "text": "Price please?"},
        )
        assert rc.status_code == 200
        assert rc.json()["execution_mode"] == "cloud"
        assert rc.json()["cloud_response"]["runId"] == "run_fm_99"


def test_supabase_auth_token_is_accepted_for_configured_owner(monkeypatch):
    from fastapi import HTTPException
    from app import auth as auth_module
    from app.auth import authenticate_owner_token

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
    from fastapi import HTTPException
    from app import auth as auth_module
    from app.auth import authenticate_owner_token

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

    try:
        authenticate_owner_token("other-user-access-token")
        assert False, "Expected HTTPException 403"
    except HTTPException as exc:
        assert exc.status_code == 403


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
