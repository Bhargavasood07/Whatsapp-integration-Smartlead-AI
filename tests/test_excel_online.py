import hashlib
import hmac
import io
import json
import time

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.auth import create_access_token
from app.config import settings
from app.main import app
from app.services import excel_online as excel_mod
from app.services.excel_online import (
    EXCEL_COLUMNS,
    ExcelOnlineService,
    ExcelPersonalAccountError,
    build_initial_workbook_bytes,
)


def test_initial_workbook_bytes_has_exact_headers():
    raw = build_initial_workbook_bytes()
    wb = load_workbook(io.BytesIO(raw))
    ws = wb["Messages"]
    headers = [cell.value for cell in next(ws.iter_rows(min_row=1, max_row=1))]
    assert tuple(headers) == EXCEL_COLUMNS


def test_excel_sync_durable_queue_inbox_and_graph_payload(tmp_path, monkeypatch):
    from app.api import excel as excel_api
    from app.db import pool
    from app.services.env_sync import persist_env_updates

    db_file = tmp_path / "excel_test.db"
    env_file = tmp_path / ".env"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "ycloud_webhook_secret", "whsec_excel_test")
    monkeypatch.setattr(settings, "target_lead_phone", "")
    monkeypatch.setattr(settings, "target_lead_name", "")
    monkeypatch.setattr(settings, "single_user_lock_enabled", False)
    monkeypatch.setattr(settings, "excel_sync_enabled", True)
    monkeypatch.setattr(settings, "ms_client_id", "ms-client-123")
    monkeypatch.setattr(settings, "ms_client_secret", "ms-secret-456")
    monkeypatch.setattr(settings, "ms_tenant_id", "organizations")
    monkeypatch.setattr(settings, "ms_refresh_token", "")
    monkeypatch.setattr(settings, "ms_excel_file_path", "WA-SmartLead-Messages.xlsx")
    monkeypatch.setattr(settings, "ms_excel_table_name", "WhatsAppMessages")
    monkeypatch.setattr(pool, "dialect", "postgres")
    monkeypatch.setattr(
        excel_api,
        "persist_env_updates",
        lambda updates: persist_env_updates(updates, env_files=[env_file]),
    )

    graph_calls: list[tuple[str, str, dict | None]] = []

    async def _fake_graph(self, method, url, *, json_body=None, content_bytes=None, content_type="application/json"):
        graph_calls.append((method, url, json_body))
        if url.endswith("/workbook/tables/WhatsAppMessages"):
            return {"id": "tbl_1", "name": "WhatsAppMessages"}
        if url.endswith("/rows/add"):
            return {"index": 0, "values": (json_body or {}).get("values")}
        return {"status": "ok"}

    monkeypatch.setattr(ExcelOnlineService, "_graph_request", _fake_graph)

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        # 1. YCloud inbound webhook saves message cleanly while MS_REFRESH_TOKEN is unset
        ev = {
            "id": "evt_excel_1",
            "type": "whatsapp.inbound_message.received",
            "whatsappInboundMessage": {
                "id": "wamid.excel.101",
                "from": "+919876543210",
                "customerProfile": {"name": "Rahul"},
                "type": "text",
                "text": {"body": "Need custom gift hampers price"},
            },
        }
        raw = json.dumps(ev).encode("utf-8")
        ts = str(int(time.time()))
        sig = hmac.new(b"whsec_excel_test", f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
        r_wh = client.post(
            "/webhooks/ycloud",
            content=raw,
            headers={"Content-Type": "application/json", "YCloud-Signature": f"t={ts},s={sig}"},
        )
        assert r_wh.status_code == 200
        assert r_wh.json() == {"status": "ok"}

        # Process queued route_event + analyze_marketing + initial pending sync_excel
        from app.api.automation import _claim_and_run_pending_jobs
        import asyncio

        async def _drain():
            async with pool.connection() as conn:
                ran = await _claim_and_run_pending_jobs(conn, limit=10)
                await conn.commit()
                return ran

        assert asyncio.run(_drain()) >= 2

        # Message exists in DB with 'pending' Excel status (message never lost!)
        inbox = client.get(
            "/chats/messages/inbox",
            headers={"Authorization": f"Bearer {token}"},
            params={"search": "919876543210", "score": "Warm"},
        )
        assert inbox.status_code == 200
        ib = inbox.json()
        assert ib["count"] == 1
        assert ib["items"][0]["wamid"] == "wamid.excel.101"
        assert ib["items"][0]["excel_sync_status"] == "pending"

        # 2. Configure Microsoft OAuth refresh token & provision workbook
        cfg = client.post(
            "/integrations/excel/configure",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "excel_sync_enabled": True,
                "ms_client_id": "ms-client-123",
                "ms_client_secret": "ms-secret-456",
                "ms_refresh_token": "ms_refresh_tok_live",
                "ms_excel_file_path": "WA-SmartLead-Messages.xlsx",
                "ms_excel_table_name": "WhatsAppMessages",
            },
        )
        assert cfg.status_code == 200
        assert cfg.json()["connected"] is True

        prov = client.post("/integrations/excel/provision-workbook", headers={"Authorization": f"Bearer {token}"})
        assert prov.status_code == 200
        assert prov.json()["status"] == "ready"

        # 3. Sync pending messages -> calls exact Graph /rows/add URL with 9 columns & Lead Score
        sync_res = client.post(
            "/integrations/excel/sync-pending",
            headers={"Authorization": f"Bearer {token}"},
            json={"limit": 50, "include_failed": True, "run_now": True},
        )
        assert sync_res.status_code == 200
        assert sync_res.json()["synced"] >= 1

        row_calls = [c for c in graph_calls if c[1].endswith("/workbook/tables/WhatsAppMessages/rows/add")]
        assert len(row_calls) >= 1
        expected_url = "https://graph.microsoft.com/v1.0/me/drive/root:/WA-SmartLead-Messages.xlsx:/workbook/tables/WhatsAppMessages/rows/add"
        rahul_calls = [c for c in row_calls if c[2]["values"][0][0] == "wamid.excel.101"]
        assert len(rahul_calls) == 1
        assert rahul_calls[0][1] == expected_url
        vals = rahul_calls[0][2]["values"][0]
        assert vals[:6] == ["wamid.excel.101", "Rahul", "+919876543210", "Need custom gift hampers price", "text", "inbound"]
        assert vals[7] in ("Hot", "Warm", "Cold")
        assert vals[8] == "Synced"

        # 4. Repeating sync-pending must NOT duplicate already synced row
        before_cnt = len(graph_calls)
        sync_again = client.post(
            "/integrations/excel/sync-pending",
            headers={"Authorization": f"Bearer {token}"},
            json={"limit": 50, "include_failed": True, "run_now": True},
        )
        assert sync_again.status_code == 200
        assert sync_again.json()["synced"] == 0
        assert len(graph_calls) == before_cnt

        # 5. Personal OneDrive error marks 'failed' cleanly on new message
        async def _fail_personal(self, method, url, **kwargs):
            if url.endswith("/rows/add"):
                raise ExcelPersonalAccountError("Personal OneDrive MSA not supported for /workbook API.")
            return {"status": "ok"}

        monkeypatch.setattr(ExcelOnlineService, "_graph_request", _fail_personal)
        ev2 = {
            "id": "evt_excel_2",
            "type": "whatsapp.inbound_message.received",
            "whatsappInboundMessage": {
                "id": "wamid.excel.102",
                "from": "+919876500000",
                "customerProfile": {"name": "Amit"},
                "type": "text",
                "text": {"body": "Want to order 20 gift boxes urgently!"},
            },
        }
        raw2 = json.dumps(ev2).encode("utf-8")
        sig2 = hmac.new(b"whsec_excel_test", f"{ts}.".encode() + raw2, hashlib.sha256).hexdigest()
        client.post("/webhooks/ycloud", content=raw2, headers={"Content-Type": "application/json", "YCloud-Signature": f"t={ts},s={sig2}"})
        asyncio.run(_drain())

        inbox_failed = client.get(
            "/chats/messages/inbox",
            headers={"Authorization": f"Bearer {token}"},
            params={"excel_status": "failed"},
        )
        assert inbox_failed.status_code == 200
        assert any(r["wamid"] == "wamid.excel.102" for r in inbox_failed.json()["items"])


def test_device_code_fernet_encryption_and_messages_feed(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from app.db import pool

    db_file = tmp_path / "excel_device.db"
    fernet_key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "excel_client_id", "entra-app-client-999")
    monkeypatch.setattr(settings, "ms_client_id", "")
    monkeypatch.setattr(settings, "ms_refresh_token", "")
    monkeypatch.setattr(settings, "excel_tenant_id", "organizations")
    monkeypatch.setattr(settings, "excel_token_encryption_key", fernet_key)
    monkeypatch.setattr(settings, "excel_workbook_path", "WA-SmartLead-Messages.xlsx")
    monkeypatch.setattr(settings, "excel_table_name", "WhatsAppMessages")
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def _fake_start(self):
        return {
            "user_code": "OM-123-XYZ",
            "device_code": "dev_code_long_1234567890",
            "verification_uri": "https://microsoft.com/devicelogin",
            "expires_in": 900,
            "interval": 5,
            "message": "Enter OM-123-XYZ at https://microsoft.com/devicelogin",
        }

    async def _fake_complete(self, device_code: str):
        assert device_code == "dev_code_long_1234567890"
        await self.save_refresh_token(
            "secret_ms_refresh_token_xyz",
            account_email="ops@omission.in",
            tenant_id="organizations",
        )
        return {"status": "connected", "message": "Microsoft Excel Online connected.", "account_email": "ops@omission.in"}

    monkeypatch.setattr(ExcelOnlineService, "start_device_login", _fake_start)
    monkeypatch.setattr(ExcelOnlineService, "complete_device_login", _fake_complete)

    token, _ = create_access_token(settings.owner_email)
    with TestClient(app) as client:
        dc = client.post("/integrations/excel/device-code", headers={"Authorization": f"Bearer {token}"})
        assert dc.status_code == 200
        assert dc.json()["user_code"] == "OM-123-XYZ"

        done = client.post(
            "/integrations/excel/complete-device-login",
            headers={"Authorization": f"Bearer {token}"},
            json={"device_code": "dev_code_long_1234567890"},
        )
        assert done.status_code == 200
        assert done.json()["status"] == "connected"

        st = client.get("/integrations/excel/status", headers={"Authorization": f"Bearer {token}"})
        assert st.status_code == 200
        assert st.json()["connected"] is True
        assert st.json()["account_email"] == "ops@omission.in"

        # Verify /chats/messages-feed returns seeded inbox messages
        feed = client.get("/chats/messages-feed", headers={"Authorization": f"Bearer {token}"})
        assert feed.status_code == 200
        assert feed.json()["count"] >= 1

        # Verify refresh token is encrypted at rest and round-trips through load_refresh_token
        import asyncio

        async def _check_db():
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT refresh_token_ciphertext FROM excel_oauth_tokens WHERE id = 1")
                    row = await cur.fetchone()
                    assert row is not None
                    assert row["refresh_token_ciphertext"] != "secret_ms_refresh_token_xyz"
            decrypted = await excel_mod.excel_online_service.load_refresh_token()
            assert decrypted == "secret_ms_refresh_token_xyz"

        asyncio.run(_check_db())
