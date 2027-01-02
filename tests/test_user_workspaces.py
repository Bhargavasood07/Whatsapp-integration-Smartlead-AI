import io
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.config import settings
from app.db_sqlite import SQLitePool
from app.main import app


def _setup_isolated_env(monkeypatch, tmp_path: Path):
    db_file = tmp_path / "smartlead_workspaces.db"
    snap_dir = tmp_path / "snapshots"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setattr(settings, "sheets_snapshot_dir", str(snap_dir))
    monkeypatch.setattr(settings, "owner_email", "owner@omission.in")
    monkeypatch.setattr(settings, "owner_password", "omission2026")
    monkeypatch.setattr(settings, "owner_password_hash", "")
    monkeypatch.setattr(settings, "wa_business_number", "+919211210387")
    monkeypatch.setattr(settings, "openwa_session_id", "sess_owner_a")
    monkeypatch.setattr(settings, "openwa_api_key", "")
    monkeypatch.setattr(settings, "openwa_webhook_secret", "")
    monkeypatch.setattr(settings, "google_sheet_id", "1OwnerOriginalSheetID000000000000000000000")
    monkeypatch.setattr(settings, "google_apps_script_url", "")
    monkeypatch.setattr(settings, "google_apps_script_secret", "")
    monkeypatch.setattr(settings, "google_sheet_auto_sync_enabled", False)
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr("app.services.env_sync.persist_env_updates", lambda *a, **kw: None)
    return db_file, snap_dir


def test_user_register_update_whatsapp_number_and_new_sheet_isolation(monkeypatch, tmp_path):
    _setup_isolated_env(monkeypatch, tmp_path)

    with TestClient(app) as client:
        owner_login = client.post(
            "/auth/login",
            json={"email": "owner@omission.in", "password": "omission2026"},
        )
        assert owner_login.status_code == 200
        owner_headers = {"Authorization": f"Bearer {owner_login.json()['access_token']}"}

        h_owner = client.get("/health", headers=owner_headers).json()
        assert h_owner["workspace_email"] == "owner@omission.in"
        assert h_owner["wa_business_number"] == "+919211210387"
        assert h_owner["google_sheet_id"] == "1OwnerOriginalSheetID000000000000000000000"

        # Register User B with their own WhatsApp number & spreadsheet
        reg = client.post(
            "/auth/register",
            json={
                "email": "sales2@omission.in",
                "display_name": "Sales Desk 2",
                "password": "pass2026",
                "wa_business_number": "+91 98111 22334",
                "google_sheet_id": "https://docs.google.com/spreadsheets/d/1UserBSheetInitialID11111111111111111111/edit#gid=0",
                "auto_create_sheet": False,
            },
        )
        assert reg.status_code == 200, reg.text
        reg_body = reg.json()
        assert reg_body["workspace"]["email"] == "sales2@omission.in"
        assert reg_body["workspace"]["wa_business_number"] == "+919811122334"
        assert reg_body["workspace"]["google_sheet_id"] == "1UserBSheetInitialID11111111111111111111"

        # Bad password fails, real password logs into User B
        assert client.post("/auth/login", json={"email": "sales2@omission.in", "password": "wrong"}).status_code == 401
        login_b = client.post("/auth/login", json={"email": "sales2@omission.in", "password": "pass2026"})
        assert login_b.status_code == 200
        b_headers = {"Authorization": f"Bearer {login_b.json()['access_token']}"}

        # Change User B's WhatsApp number and new spreadsheet URL & save
        upd = client.put(
            "/workspaces/current",
            headers=b_headers,
            json={
                "wa_business_number": "+91 99001 12233",
                "google_sheet_id": "https://docs.google.com/spreadsheets/d/1UserBBrandNewSheet22222222222222222222/edit#gid=0",
                "openwa_session_id": "sess_sales2_new",
                "google_sheet_tab": "Sales2Leads",
            },
        )
        assert upd.status_code == 200, upd.text
        upd_body = upd.json()
        assert upd_body["status"] == "saved"
        assert upd_body["sheet_changed"] is True
        assert upd_body["workspace"]["wa_business_number"] == "+919900112233"
        assert upd_body["workspace"]["google_sheet_id"] == "1UserBBrandNewSheet22222222222222222222"
        assert upd_body["workspace"]["google_sheet_tab"] == "Sales2Leads"

        # Confirm User B endpoints reflect saved changes
        h_b = client.get("/health", headers=b_headers).json()
        assert h_b["workspace_email"] == "sales2@omission.in"
        assert h_b["wa_business_number"] == "+919900112233"
        assert h_b["google_sheet_id"] == "1UserBBrandNewSheet22222222222222222222"

        st_b = client.get("/integrations/sheets/status", headers=b_headers).json()
        assert st_b["google_sheet_id"] == "1UserBBrandNewSheet22222222222222222222"
        assert st_b["lead_tab"] == "Sales2Leads"

        agent_b = client.get("/automation/agent-status", headers=b_headers).json()
        assert agent_b["wa_business_number"] == "+919900112233"

        # User A's WhatsApp number & spreadsheet must remain completely unchanged
        h_owner_after = client.get("/health", headers=owner_headers).json()
        assert h_owner_after["wa_business_number"] == "+919211210387"
        assert h_owner_after["google_sheet_id"] == "1OwnerOriginalSheetID000000000000000000000"


def test_auto_create_new_sheet_and_starter_xlsx(monkeypatch, tmp_path):
    _setup_isolated_env(monkeypatch, tmp_path)

    with TestClient(app) as client:
        owner_tok = client.post(
            "/auth/login",
            json={"email": "owner@omission.in", "password": "omission2026"},
        ).json()["access_token"]
        owner_headers = {"Authorization": f"Bearer {owner_tok}"}

        # 1. Mock Service Account creation -> auto-creates a brand-new sheet and saves it
        monkeypatch.setattr(
            "app.api.workspaces.create_new_google_spreadsheet_sync",
            lambda title, **kw: {
                "google_sheet_id": "1AutoCreatedSheetUserC33333333333333333",
                "google_sheet_url": "https://docs.google.com/spreadsheets/d/1AutoCreatedSheetUserC33333333333333333/edit#gid=0",
                "title": title,
            },
        )
        created = client.post(
            "/workspaces",
            headers=owner_headers,
            json={
                "email": "userc@omission.in",
                "display_name": "User C",
                "password": "passC2026",
                "wa_business_number": "+919822233445",
                "auto_create_sheet": True,
            },
        )
        assert created.status_code == 200, created.text
        c_body = created.json()
        assert c_body["created_remote_sheet"] is True
        assert c_body["workspace"]["google_sheet_id"] == "1AutoCreatedSheetUserC33333333333333333"

        # 2. Download 5-tab starter .xlsx for userc@omission.in
        xlsx_resp = client.get("/workspaces/userc@omission.in/starter-xlsx", headers=owner_headers)
        assert xlsx_resp.status_code == 200
        wb = load_workbook(io.BytesIO(xlsx_resp.content))
        assert wb.sheetnames == [
            "WhatsAppLeads",
            "WhatsAppMessages",
            "AnalyticsSummary",
            "OldSheetSnapshot",
            "VerificationHistory",
        ]

        # 3. Simulate missing Service Account -> graceful fallback instructions
        def _raise_sa(*args, **kwargs):
            raise RuntimeError("Service Account JSON not configured")

        monkeypatch.setattr("app.api.workspaces.create_new_google_spreadsheet_sync", _raise_sa)
        fallback = client.post(
            "/workspaces/userc@omission.in/create-sheet",
            headers=owner_headers,
            json={"title": "Manual Sheet"},
        )
        assert fallback.status_code == 200
        fb = fallback.json()
        assert fb["status"] == "needs_new_sheet_url"
        assert fb["created_remote"] is False
        assert fb["sheets_new_url"] == "https://sheets.new"


def test_multi_user_data_webhook_and_switch_isolation(monkeypatch, tmp_path):
    _setup_isolated_env(monkeypatch, tmp_path)

    with TestClient(app) as client:
        owner_tok = client.post(
            "/auth/login",
            json={"email": "owner@omission.in", "password": "omission2026"},
        ).json()["access_token"]
        owner_headers = {"Authorization": f"Bearer {owner_tok}"}

        client.post(
            "/workspaces",
            headers=owner_headers,
            json={
                "email": "branch2@omission.in",
                "display_name": "Branch 2",
                "password": "branch2pass",
                "wa_business_number": "+919700011223",
                "openwa_session_id": "sess_branch_2",
                "google_sheet_id": "1Branch2SheetID44444444444444444444444",
                "auto_create_sheet": False,
            },
        )

        # Ingest a lead with the SAME customer phone (+919000000001) into BOTH workspaces
        r1 = client.post(
            "/integrations/sheets/n8n-ingest",
            headers=owner_headers,
            json={
                "phone": "+919000000001",
                "client_name": "Client For Owner",
                "message": "Need 50 boxes urgently by Friday",
                "workspace_email": "owner@omission.in",
            },
        )
        assert r1.status_code == 200, r1.text

        r2 = client.post(
            "/integrations/sheets/n8n-ingest",
            headers=owner_headers,
            json={
                "phone": "+919000000001",
                "client_name": "Client For Branch2",
                "message": "Need 25 custom hampers by Monday",
                "business_number": "+919700011223",
            },
        )
        assert r2.status_code == 200, r2.text

        # OpenWA webhook matching session_id="sess_branch_2" routes strictly into branch2
        wh = client.post(
            "/webhooks/openwa",
            json={
                "event": "message.received",
                "sessionId": "sess_branch_2",
                "data": {
                    "id": "owa_branch2_msg_1",
                    "chatId": "919888777666@c.us",
                    "from": "919888777666@c.us",
                    "senderPhone": "+919888777666",
                    "type": "text",
                    "body": "Need 100 corporate gifts next week please share rate",
                    "contact": {"name": "Branch2 Prospect"},
                },
            },
        )
        assert wh.status_code == 200, wh.text

        # Owner sees "Client For Owner" (plus any preview seed rows), never Branch 2's leads
        leads_owner = client.get("/leads", headers=owner_headers).json()["items"]
        owner_names = {row["client_name"] for row in leads_owner}
        assert "Client For Owner" in owner_names
        assert "Client For Branch2" not in owner_names
        assert "Branch2 Prospect" not in owner_names

        # Owner switches active workspace to branch2@omission.in
        sw = client.post("/workspaces/branch2@omission.in/switch", headers=owner_headers)
        assert sw.status_code == 200
        b2_tok = sw.json()["access_token"]
        b2_headers = {"Authorization": f"Bearer {b2_tok}"}

        leads_b2 = client.get("/leads", headers=b2_headers).json()["items"]
        b2_names = {row["client_name"] for row in leads_b2}
        assert b2_names == {"Client For Branch2", "Branch2 Prospect"}

        # Non-owner user cannot edit primary owner's workspace
        forbidden = client.put(
            "/workspaces/owner@omission.in",
            headers=b2_headers,
            json={"wa_business_number": "+910000000000"},
        )
        assert forbidden.status_code == 403


def test_legacy_sqlite_contacts_migration_preserves_data(tmp_path):
    db_file = tmp_path / "legacy_contacts.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE contacts (
            id TEXT PRIMARY KEY,
            phone TEXT UNIQUE NOT NULL,
            name TEXT,
            opted_out INTEGER NOT NULL DEFAULT 0,
            bot_paused_until TEXT,
            last_inbound_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE leads (
            id TEXT PRIMARY KEY,
            contact_id TEXT NOT NULL UNIQUE REFERENCES contacts(id) ON DELETE CASCADE,
            score TEXT NOT NULL DEFAULT 'Warm'
        );
        INSERT INTO contacts (id, phone, name) VALUES ('c1', '+919111111111', 'Legacy Client');
        INSERT INTO leads (id, contact_id, score) VALUES ('l1', 'c1', 'Hot');
        """
    )
    conn.commit()
    conn.close()

    import asyncio

    async def _run():
        p = SQLitePool(str(db_file))
        p.open_sync()
        async with p.connection() as pconn:
            async with pconn.cursor() as cur:
                await cur.execute("SELECT id, phone, name, workspace_email FROM contacts WHERE id = 'c1'")
                row = await cur.fetchone()
                assert row is not None
                assert row["workspace_email"] == "owner@omission.in"
                assert row["name"] == "Legacy Client"

                # Same customer phone allowed for second user workspace
                await cur.execute(
                    "INSERT INTO contacts (id, workspace_email, phone, name) VALUES ('c2', 'user2@omission.in', '+919111111111', 'User2 Client')"
                )
                await cur.execute("SELECT COUNT(*) AS cnt FROM contacts")
                assert (await cur.fetchone())["cnt"] == 2
                await cur.execute("SELECT score FROM leads WHERE contact_id = 'c1'")
                assert (await cur.fetchone())["score"] == "Hot"
        p.close_sync()

    asyncio.run(_run())
