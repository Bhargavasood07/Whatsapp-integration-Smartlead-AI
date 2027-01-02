import io
import json
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient

from app.auth import create_access_token
from app.config import settings
from app.main import app
from app.services.lead_extractor import extract_lead_order_fields
from app.services.sheets import (
    SHEET_LEAD_HEADERS,
    extract_google_sheet_id,
)


def test_lead_extractor_avoids_false_positive_rate_qty_and_delivery():
    marketing_msg = extract_lead_order_fields(
        "Become Placement-Ready! Exclusive offers, internship and career guidance in AI.",
        sender_name="High-Paying Tech Careers",
    )
    assert marketing_msg["rate"] is None
    assert marketing_msg["delivery_through"] is None

    tracking_msg = extract_lead_order_fields(
        "Where is my order ORD-4089? Please share tracking status.",
        sender_name="Rhea Sen",
    )
    assert tracking_msg["order_quantity"] is None

    real_order = extract_lead_order_fields(
        "Urgent order of 30 luxury wedding gift hampers for Ananya Kapoor at ₹650/box due 18 Mar via BlueDart.",
        sender_name="Aarav",
    )
    assert real_order["score"] == "Hot"
    assert real_order["order_quantity"] == "30 hampers"
    assert real_order["rate"] == "₹650/box"
    assert real_order["client_name"] == "Ananya Kapoor"
    assert real_order["delivery_through"] == "BlueDart Courier"

    hindi_tshirt = extract_lead_order_fields(
        "नमस्ते जी 😊 क्या आपको अपनी स्टाफ, टीम या बिजनेस के लिए टी-शर्ट प्रिंट करवानी है ?",
        sender_name="Ranjeeta omissionofficial2",
    )
    assert hindi_tshirt["score"] == "Warm"
    assert hindi_tshirt["service_needed"] == "Custom T-Shirt & Apparel Printing"


def test_extract_google_sheet_id_handles_full_url():
    url = "https://docs.google.com/spreadsheets/d/1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98/edit?gid=0#gid=0"
    assert extract_google_sheet_id(url) == "1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98"
    assert extract_google_sheet_id("1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98") == "1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98"


def test_google_sheet_primary_n8n_ingest_no_excel_and_two_way_sync(tmp_path, monkeypatch):
    from app.db import pool
    import app.services.sheets as sheets_mod

    db_file = tmp_path / "sheets_crm_test.db"
    bogus_xlsx = tmp_path / "ShouldNotBeCreated.xlsx"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "n8n_webhook_secret", "n8n_sheets_test_secret")
    monkeypatch.setattr(settings, "excel_sync_enabled", False)
    monkeypatch.setattr(settings, "excel_local_file_path", str(bogus_xlsx))
    monkeypatch.setattr(settings, "google_sheet_id", "1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98")
    monkeypatch.setattr(settings, "google_sheet_tab", "WhatsAppLeads")
    monkeypatch.setattr(settings, "google_sheet_messages_tab", "WhatsAppMessages")
    monkeypatch.setattr(settings, "google_sheet_analytics_tab", "AnalyticsSummary")
    monkeypatch.setattr(settings, "google_apps_script_url", "https://script.google.com/macros/s/test-deploy/exec")
    monkeypatch.setattr(settings, "google_apps_script_secret", "gas_test_secret")
    monkeypatch.setattr(settings, "google_sheet_auto_sync_enabled", True)
    monkeypatch.setattr(settings, "google_sheet_sync_interval_seconds", 20)
    monkeypatch.setattr(settings, "dashboard_refresh_seconds", 15)
    monkeypatch.setattr(settings, "sheets_snapshot_dir", str(tmp_path / "snapshots"))
    monkeypatch.setattr(pool, "dialect", "postgres")

    remote_sheet_state = {"lead_rows": [], "msg_rows": [], "analytics_rows": [], "calls": []}

    async def fake_read(lead_tab: str):
        remote_sheet_state["calls"].append(("read", lead_tab))
        rows = []
        for r in remote_sheet_state["lead_rows"]:
            rows.append({SHEET_LEAD_HEADERS[i]: (r[i] if i < len(r) else "") for i in range(len(SHEET_LEAD_HEADERS))})
        return rows

    async def fake_push(**kwargs):
        remote_sheet_state["calls"].append(("push", kwargs["lead_tab"], len(kwargs["lead_rows"])))
        remote_sheet_state["lead_rows"] = kwargs["lead_rows"]
        remote_sheet_state["msg_rows"] = kwargs["msg_rows"]
        remote_sheet_state["analytics_rows"] = kwargs["analytics_rows"]
        return {"status": "ok", "leads_written": len(kwargs["lead_rows"])}

    monkeypatch.setattr(sheets_mod, "_apps_script_read_leads", fake_read)
    monkeypatch.setattr(sheets_mod, "_apps_script_push_all", fake_push)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # 1. Optimized n8n ingest writes to DB + pushes directly to Google Sheet (NOT Excel)
        resp = client.post(
            "/integrations/sheets/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_sheets_test_secret"},
            json={
                "phone": "+919811122233",
                "sender_name": "Neha Sharma",
                "message": "Urgent order of 60 matte rigid gift boxes for Acme Corp at ₹420/box due 25 Feb via DTDC.",
                "message_id": "openwa_gs_test_1",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "stored"
        assert body["score"] == "Hot"
        assert body["google_sheet"]["status"] == "synced"
        assert body["google_sheet"]["transport"] == "apps_script"
        assert not bogus_xlsx.exists()
        assert len(remote_sheet_state["lead_rows"]) == 7  # 6 seeded demo leads + 1 new ingested

        phone_idx = SHEET_LEAD_HEADERS.index("Phone Number")
        acme_pos = next(i for i, r in enumerate(remote_sheet_state["lead_rows"]) if r[phone_idx] == "+919811122233")
        assert remote_sheet_state["lead_rows"][acme_pos][1] == "Hot"
        assert remote_sheet_state["lead_rows"][acme_pos][2] == "Acme Corp"
        assert remote_sheet_state["lead_rows"][acme_pos][6] == "₹420/box"

        # 2. Simulate user manually editing a cell in Google Sheet (Stage -> Converted, Rate -> ₹450/box)
        # AND adding a brand new manual lead row directly in the Google Sheet!
        edited_row = list(remote_sheet_state["lead_rows"][acme_pos])
        edited_row[SHEET_LEAD_HEADERS.index("Stage")] = "Converted"
        edited_row[SHEET_LEAD_HEADERS.index("Rate")] = "₹450/box"
        remote_sheet_state["lead_rows"][acme_pos] = edited_row

        new_manual_row = [""] * len(SHEET_LEAD_HEADERS)
        new_manual_row[SHEET_LEAD_HEADERS.index("Lead Score")] = "Warm"
        new_manual_row[SHEET_LEAD_HEADERS.index("Client Name")] = "Vikram Studio"
        new_manual_row[SHEET_LEAD_HEADERS.index("Phone Number")] = "+919900112233"
        new_manual_row[SHEET_LEAD_HEADERS.index("Service Needed")] = "Logo Hampers"
        new_manual_row[SHEET_LEAD_HEADERS.index("Stage")] = "Negotiating"
        remote_sheet_state["lead_rows"].append(new_manual_row)

        # 3. 30s scheduled bidirectional sync pulls Google Sheet edits into DB + updates Analytics & Sheet
        sync_resp = client.post(
            "/integrations/sheets/sync-bidirectional",
            headers={"X-N8N-Secret": "n8n_sheets_test_secret"},
            json={},
        )
        assert sync_resp.status_code == 200
        sdata = sync_resp.json()
        assert sdata["sheet_edits_applied"] == 2
        assert sdata["rows_synced"] == 8
        assert sdata["status"] == "synced"

        # 4. Verify Website endpoints immediately reflect Google Sheet edits & new manual lead
        leads_resp = client.get("/leads", headers=headers)
        assert leads_resp.status_code == 200
        items = leads_resp.json()["items"]
        by_phone = {item["phone"]: item for item in items}
        assert by_phone["+919811122233"]["stage"] == "Converted"
        assert by_phone["+919811122233"]["rate"] == "₹450/box"
        assert by_phone["+919900112233"]["name"] == "Vikram Studio"
        assert by_phone["+919900112233"]["stage"] == "Negotiating"

        # 5. Check instant Apps Script onEdit webhook push from Google Sheet -> DB
        on_edit_resp = client.post(
            "/integrations/sheets/apps-script-edit",
            json={
                "secret": "gas_test_secret",
                "row": {
                    "Phone Number": "+919900112233",
                    "Lead Score": "Hot",
                    "Summary / Notes": "Confirmed payment via Sheet edit",
                },
            },
        )
        assert on_edit_resp.status_code == 200
        assert on_edit_resp.json()["edits_applied"] == 1

        leads_after = client.get("/leads", headers=headers).json()["items"]
        vikram = [l for l in leads_after if l["phone"] == "+919900112233"][0]
        assert vikram["score"] == "Hot"
        assert "Confirmed payment via Sheet edit" in (vikram["notes"] or "")

        # 6. Check analysis, CSV, and secret-authenticated 30s feed endpoint matching Google Sheet schema
        ana = client.get("/integrations/sheets/leads-analysis", headers=headers).json()
        assert ana["total_leads"] == 8
        assert ana["hot_count"] >= 2
        assert ana["last_analysis_metrics"]["analysis_ms"] >= 0
        csv_resp = client.get("/integrations/sheets/export-csv", headers=headers)
        assert csv_resp.status_code == 200
        assert "Client Name" in csv_resp.text
        assert "Vikram Studio" in csv_resp.text

        bad_feed = client.get("/integrations/sheets/feed", params={"secret": "wrong"})
        assert bad_feed.status_code == 401
        ok_feed = client.get("/integrations/sheets/feed", params={"secret": "gas_test_secret"})
        assert ok_feed.status_code == 200
        feed_data = ok_feed.json()
        assert feed_data["leads_tab"] == "WhatsAppLeads"
        assert len(feed_data["lead_rows"]) == 8
        assert feed_data["last_analysis_metrics"]["analysis_ms"] >= 0

        # 7. Check millisecond inline analysis on direct OpenWA webhook ingest
        monkeypatch.setattr(settings, "openwa_webhook_secret", "owa_inline_sec")
        monkeypatch.setattr(settings, "openwa_api_key", "")
        inline_resp = client.post(
            "/webhooks/openwa?secret=owa_inline_sec",
            json={
                "event": "message.received",
                "sessionId": "test-sess",
                "data": {
                    "id": "inline_fast_1",
                    "from": "919777888999@c.us",
                    "chatId": "919777888999@c.us",
                    "body": "Need 25 custom printed T-shirts for team event by Friday.",
                    "type": "text",
                    "fromMe": False,
                    "contact": {"pushName": "Ritu Sharma"},
                },
            },
        )
        assert inline_resp.status_code == 200
        inline_json = inline_resp.json()
        assert inline_json["events_queued"] == 1
        assert inline_json["analysis_ms"] >= 0
        assert inline_json["analysis_ms"] < 2000

        hlth = client.get("/health").json()
        assert hlth["last_analysis_metrics"]["phone"] == "+919777888999"
        assert not bogus_xlsx.exists()


def test_daily_sheet_verification_rollover_diff_and_downloads(tmp_path, monkeypatch):
    from app.db import pool
    import app.services.sheets as sheets_mod

    db_file = tmp_path / "sheets_daily_verify.db"
    snap_dir = tmp_path / "snapshots"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "n8n_webhook_secret", "n8n_verify_secret")
    monkeypatch.setattr(settings, "excel_sync_enabled", False)
    monkeypatch.setattr(settings, "google_sheet_id", "1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98")
    monkeypatch.setattr(settings, "google_apps_script_url", "")
    monkeypatch.setattr(settings, "sheets_snapshot_dir", str(snap_dir))
    monkeypatch.setattr(pool, "dialect", "postgres")

    async def noop_notify(*args, **kwargs):
        return None

    monkeypatch.setattr(sheets_mod, "notify_n8n", noop_notify)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # 1. Force capture initial Old Sheet baseline
        r1 = client.post(
            "/integrations/sheets/daily-rollover?force=true&sync_google_sheet=false",
            headers={"X-N8N-Secret": "n8n_verify_secret"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["rolled_over"] is True
        old_sha_initial = d1["diff"]["old_sha256"]
        old_count_initial = d1["diff"]["old_lead_count"]

        # 2. Ingest a new WhatsApp lead today -> New Sheet must diverge from Old Sheet
        ing = client.post(
            "/integrations/sheets/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_verify_secret"},
            json={
                "phone": "+919555444333",
                "sender_name": "Arohi Events",
                "message": "Need 100 gold foil rigid hampers due Monday via BlueDart at ₹550/box.",
                "message_id": "verify_new_lead_1",
            },
        )
        assert ing.status_code == 200

        # 3. Verification status automatically refreshes today's New Sheet and compares against Old Sheet
        st_resp = client.get("/integrations/sheets/verification/status", headers=headers)
        assert st_resp.status_code == 200
        vdata = st_resp.json()
        diff = vdata["diff"]
        assert diff["verification_status"] == "VERIFIED"
        assert diff["old_lead_count"] == old_count_initial
        assert diff["new_lead_count"] == old_count_initial + 1
        assert diff["added_count"] >= 1
        assert diff["old_sha256"] == old_sha_initial or diff["old_sha256"] != diff["new_sha256"]
        assert diff["old_sha256"] != diff["new_sha256"]
        assert any(r["Phone Number"] == "+919555444333" and r["Status"] == "NEW" for r in diff["diff_rows"])

        # 4. Old Sheet download vs New Sheet download vs Diff CSV vs Complete Verification ZIP
        old_csv = client.get("/integrations/sheets/verification/download?which=old&kind=leads", headers=headers)
        assert old_csv.status_code == 200
        assert "OLD-WhatsAppLeads" in old_csv.headers["content-disposition"]
        assert "Arohi Events" not in old_csv.text

        new_csv = client.get("/integrations/sheets/verification/download?which=new&kind=leads", headers=headers)
        assert new_csv.status_code == 200
        assert "NEW-WhatsAppLeads" in new_csv.headers["content-disposition"]
        assert "Arohi Events" in new_csv.text
        assert "+919555444333" in new_csv.text

        diff_csv = client.get("/integrations/sheets/verification/download?which=diff", headers=headers)
        assert diff_csv.status_code == 200
        assert "NEW" in diff_csv.text
        assert "+919555444333" in diff_csv.text

        zip_resp = client.get("/integrations/sheets/verification/download?which=bundle", headers=headers)
        assert zip_resp.status_code == 200
        assert "application/zip" in zip_resp.headers["content-type"]
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            names = zf.namelist()
            assert any(n.startswith("old_sheet/WhatsAppLeads_") for n in names)
            assert any(n.startswith("new_sheet/WhatsAppLeads_") for n in names)
            assert any(n.startswith("old_sheet/OldSheet_") and n.endswith(".xlsx") for n in names)
            assert any(n.startswith("new_sheet/NewSheet_") and n.endswith(".xlsx") for n in names)
            assert any(n.startswith("verification/Verification_Comparison_") and n.endswith(".xlsx") for n in names)
            assert "verification/Old_vs_New_Verification_Report.csv" in names
            assert "verification/verification_manifest.json" in names
            manifest = json.loads(zf.read("verification/verification_manifest.json").decode("utf-8"))
            assert manifest["verification_status"] == "VERIFIED"
            assert manifest["summary"]["added_count"] >= 1

        for which_x in ("old_xlsx", "new_xlsx", "comparison_xlsx"):
            rx = client.get(f"/integrations/sheets/verification/download?which={which_x}", headers=headers)
            assert rx.status_code == 200
            assert "spreadsheetml.sheet" in rx.headers["content-type"]
            assert rx.content[:2] == b"PK"


def test_openwa_and_google_sheets_n8n_workflows_valid():
    auto_dir = Path(__file__).resolve().parents[1] / "automation"
    for fname in ("openwa_lead_qualification.json", "openwa_google_sheets_sync.json", "daily_sheet_verification.json"):
        raw = (auto_dir / fname).read_text(encoding="utf-8")
        assert "owa_k1_" not in raw
        data = json.loads(raw)
        nodes = data.get("nodes") or []
        names = {n["name"] for n in nodes}
        assert len(nodes) >= 8
        for src, outputs in (data.get("connections") or {}).items():
            assert src in names, f"Missing source node {src} in {fname}"
            for branch in outputs.get("main", []):
                for edge in branch:
                    assert edge["node"] in names, f"Missing target node {edge['node']} in {fname}"


def test_cloud_default_owner_credentials_and_password_override(monkeypatch):
    from app.config import Settings, _DEFAULT_OWNER_PASSWORD_HASH
    from app.auth import verify_password

    cloud_defaults = Settings(_env_file=None)
    assert cloud_defaults.owner_email == "owner@omission.in"
    assert cloud_defaults.owner_password_hash == _DEFAULT_OWNER_PASSWORD_HASH

    monkeypatch.setattr(settings, "owner_email", cloud_defaults.owner_email)
    monkeypatch.setattr(settings, "owner_password_hash", cloud_defaults.owner_password_hash)
    monkeypatch.setattr(settings, "owner_password", "")

    with TestClient(app) as client:
        ok = client.post("/auth/login", json={"email": "  owner@omission.in ", "password": "omission2026"})
        assert ok.status_code == 200
        assert ok.json()["access_token"]
        bad = client.post("/auth/login", json={"email": "owner@omission.in", "password": "wrong-password"})
        assert bad.status_code == 401

    # Explicit OWNER_PASSWORD override supersedes default hash
    monkeypatch.setattr(settings, "owner_password", "CustomOverride#99")
    assert verify_password("CustomOverride#99") is True
    assert verify_password("omission2026") is False


def test_cloud_service_account_json_cors_and_safe_sheet_hydration(tmp_path, monkeypatch):
    from app.config import Settings
    from app.db import pool
    import app.services.sheets as sheets_mod

    cloud_defaults = Settings(_env_file=None)
    assert "https://whatsapp-integration-smartlead-ai-ec94tukzrjmxvtwrqexbtj.streamlit.app" in cloud_defaults.cors_origin_list

    sa_payload = json.dumps(
        {
            "type": "service_account",
            "client_email": "smartlead-sync@demo-project.iam.gserviceaccount.com",
            "private_key": "-----BEGIN PRIVATE KEY-----\nTEST\n-----END PRIVATE KEY-----\n",
        }
    )
    monkeypatch.setattr(settings, "google_sheet_id", "1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98")
    monkeypatch.setattr(settings, "google_service_account_json", sa_payload)
    info = sheets_mod.get_sheets_transport_info()
    assert info["transport"] == "service_account"
    assert info["service_account_configured"] is True
    assert info["service_account_email"] == "smartlead-sync@demo-project.iam.gserviceaccount.com"

    # Also test safe hydration of untouched Cloud seed DB from live Google Sheet
    db_file = tmp_path / "cloud_hydrate.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "google_service_account_json", "")
    monkeypatch.setattr(settings, "google_apps_script_url", "https://script.google.com/macros/s/cloud-hydrate/exec")
    monkeypatch.setattr(settings, "google_apps_script_secret", "cloud_sec")
    monkeypatch.setattr(settings, "sheets_snapshot_dir", str(tmp_path / "snaps"))
    monkeypatch.setattr(pool, "dialect", "postgres")

    remote_state = {
        "rows": [
            {
                "Lead ID": "remote-lead-1",
                "Lead Score": "Hot",
                "Client Name": "Meera Fabrics",
                "Sender Name": "Meera",
                "Phone Number": "+919811122233",
                "Order Quantity": "80 pcs",
                "Rate": "₹420/pc",
                "Quality": "Cotton 220 GSM",
                "Time Due": "Friday",
                "Size of Order": "Large (80 units)",
                "Service Needed": "Custom T-Shirt & Apparel Printing",
                "Delivery Through": "BlueDart Courier",
                "Stage": "Negotiating",
                "Follow-up Status": "scheduled",
                "Summary / Notes": "Confirmed mockup",
                "Last Message": "Order #2: need 80 cotton printed shirts by Friday via BlueDart",
                "Order List": "Order #2 (2 orders)",
            }
        ],
        "pushed": [],
    }

    async def fake_read(lead_tab: str):
        return remote_state["rows"]

    async def fake_push(**kwargs):
        remote_state["pushed"] = kwargs["lead_rows"]
        return {"status": "ok", "leads_written": len(kwargs["lead_rows"])}

    monkeypatch.setattr(sheets_mod, "_apps_script_read_leads", fake_read)
    monkeypatch.setattr(sheets_mod, "_apps_script_push_all", fake_push)

    token, _ = create_access_token(settings.owner_email)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        cors_resp = client.get(
            "/health",
            headers={"Origin": "https://whatsapp-integration-smartlead-ai-ec94tukzrjmxvtwrqexbtj.streamlit.app"},
        )
        assert cors_resp.status_code == 200
        assert (
            cors_resp.headers.get("access-control-allow-origin")
            == "https://whatsapp-integration-smartlead-ai-ec94tukzrjmxvtwrqexbtj.streamlit.app"
        )

        sync_resp = client.post("/integrations/sheets/sync-now", headers=headers)
        assert sync_resp.status_code == 200
        assert sync_resp.json()["sheet_edits_applied"] >= 1

        leads = client.get("/leads", headers=headers).json()["items"]
        phones = {l["phone"] for l in leads}
        assert "+919811122233" in phones
        assert "+919800000101" not in phones
        assert len(remote_state["pushed"]) == 1
