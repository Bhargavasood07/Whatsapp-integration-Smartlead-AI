import io
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.auth import create_access_token
from app.config import settings
from app.main import app
from app.services.excel_workbook import EXCEL_LEAD_HEADERS, analyze_excel_workbook, upsert_lead_entry_to_excel
from app.services.lead_extractor import extract_lead_order_fields


def test_lead_order_extractor_all_fields_hot_warm_cold():
    hot = extract_lead_order_fields(
        "Hi! Urgent order for 45 luxury wedding gift hampers (10x8x4 inch, gold foil) "
        "for Riya Weddings at ₹550/box, due next Friday via BlueDart courier.",
        sender_name="Aarav Mehta",
    )
    assert hot["score"] == "Hot"
    assert hot["client_name"] == "Riya Weddings"
    assert hot["sender_name"] == "Aarav Mehta"
    assert hot["order_quantity"] == "45 hampers"
    assert hot["rate"] == "₹550/box"
    assert "Luxury" in (hot["quality"] or "")
    assert "Gold Foil" in (hot["quality"] or "")
    assert hot["time_due"] == "next Friday"
    assert "10x8x4 inch" in (hot["order_size"] or "")
    assert hot["service_needed"] == "Custom Wedding Gift Hampers"
    assert hot["delivery_through"] == "BlueDart Courier"

    warm = extract_lead_order_fields(
        "Please share quote and rate for 80 rigid matte corporate gift boxes.",
        sender_name="Sneha Patel",
    )
    assert warm["score"] == "Warm"
    assert warm["order_quantity"] == "80 boxes"
    assert "Rigid Board" in (warm["quality"] or "")
    assert "Large (80 units)" in (warm["order_size"] or "")
    assert warm["service_needed"] == "Corporate Gifting & Hampers"

    cold = extract_lead_order_fields("Hello, just checking your catalog.", sender_name="Rohan")
    assert cold["score"] == "Cold"
    assert cold["sender_name"] == "Rohan"


def test_excel_workbook_upsert_analyze_and_api_n8n_ingest(tmp_path, monkeypatch):
    from app.db import pool

    db_file = tmp_path / "excel_leads_test.db"
    xlsx_file = tmp_path / "WA-SmartLead-Leads.xlsx"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "n8n_webhook_secret", "n8n_excel_secret_test")
    monkeypatch.setattr(settings, "excel_sync_enabled", True)
    monkeypatch.setattr(settings, "excel_local_file_path", str(xlsx_file))
    monkeypatch.setattr(pool, "dialect", "postgres")

    token, _ = create_access_token(settings.owner_email)
    owner_hdrs = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # 1. Unauthorized n8n-ingest rejected
        bad = client.post(
            "/integrations/excel/n8n-ingest",
            json={"phone": "+919822334455", "message": "Test"},
            headers={"X-N8N-Secret": "wrong"},
        )
        assert bad.status_code == 401

        # 2. Authorized n8n-ingest stores Hot lead + 9 order attributes into Excel & DB
        r_hot = client.post(
            "/integrations/excel/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_excel_secret_test"},
            json={
                "phone": "+919822334455",
                "sender_name": "Aarav Mehta",
                "message_id": "owa_excel_msg_1",
                "message": (
                    "Hi! Urgent order for 45 luxury wedding gift hampers (10x8x4 inch, gold foil) "
                    "for Riya Weddings at ₹550/box, due next Friday via BlueDart courier."
                ),
            },
        )
        assert r_hot.status_code == 200
        hb = r_hot.json()
        assert hb["status"] == "stored"
        assert hb["score"] == "Hot"
        assert hb["extracted"]["client_name"] == "Riya Weddings"
        assert hb["extracted"]["sender_name"] == "Aarav Mehta"
        assert hb["extracted"]["delivery_through"] == "BlueDart Courier"

        # 3. Store Warm & Cold leads via n8n-ingest
        r_warm = client.post(
            "/integrations/excel/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_excel_secret_test"},
            json={
                "phone": "+919833445566",
                "sender_name": "Kavita Verma",
                "message_id": "owa_excel_msg_2",
                "message": "Quote needed for 60 kraft corporate boxes, budget Rs 250/box.",
            },
        )
        assert r_warm.status_code == 200
        assert r_warm.json()["score"] == "Warm"

        r_cold = client.post(
            "/integrations/excel/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_excel_secret_test"},
            json={
                "phone": "+919844556677",
                "sender_name": "Vikram",
                "message_id": "owa_excel_msg_3",
                "message": "Hi, just browsing your collection.",
            },
        )
        assert r_cold.status_code == 200
        assert r_cold.json()["score"] == "Cold"

        # 4. Excel workbook analysis endpoint reads real .xlsx
        ana = client.get("/integrations/excel/leads-analysis", headers=owner_hdrs)
        assert ana.status_code == 200
        ab = ana.json()
        assert ab["file_exists"] is True
        assert ab["hot_count"] >= 1
        assert ab["warm_count"] >= 1
        assert ab["cold_count"] >= 1
        assert ab["by_delivery"]["BlueDart Courier"] == 1
        assert ab["field_coverage"]["Rate"] >= 2

        # 5. Leads API returns new columns & PATCH updates Excel too
        leads_res = client.get("/leads", headers=owner_hdrs)
        assert leads_res.status_code == 200
        items = leads_res.json()["items"]
        riya = next(l for l in items if l["phone"] == "+919822334455")
        assert riya["client_name"] == "Riya Weddings"
        assert riya["delivery_through"] == "BlueDart Courier"

        patch_res = client.patch(
            f"/leads/{riya['id']}",
            headers=owner_hdrs,
            json={"rate": "₹525/box", "delivery_through": "DTDC Express"},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["lead"]["rate"] == "₹525/box"

        # 6. Download endpoint streams valid Excel .xlsx bytes
        dl = client.get("/integrations/excel/download", headers=owner_hdrs)
        assert dl.status_code == 200
        wb = load_workbook(io.BytesIO(dl.content))
        assert {"WhatsAppLeads", "WhatsAppMessages", "LeadAnalysisSummary"}.issubset(set(wb.sheetnames))
        ws = wb["WhatsAppLeads"]
        headers = tuple(cell.value for cell in next(ws.iter_rows(min_row=1, max_row=1)))
        assert headers == EXCEL_LEAD_HEADERS

        ws_sum = wb["LeadAnalysisSummary"]
        assert "=COUNTIF(" in str(ws_sum["B5"].value)

    # Confirm updated rate synced cleanly into Excel file
    analyzed_after = analyze_excel_workbook(xlsx_file)
    riya_excel = next(r for r in analyzed_after["rows"] if r["Phone Number"] == "+919822334455")
    assert riya_excel["Rate"] == "₹525/box"
    assert riya_excel["Delivery Through"] == "DTDC Express"


def test_openwa_and_excel_n8n_workflows_valid():
    auto_dir = Path(__file__).resolve().parents[1] / "automation"
    for fname in ("openwa_lead_qualification.json", "openwa_excel_lead_sync.json"):
        raw = (auto_dir / fname).read_text(encoding="utf-8")
        assert "owa_k1_" not in raw
        data = json.loads(raw)
        nodes = data.get("nodes") or []
        names = {n["name"] for n in nodes}
        assert len(nodes) >= 6
        for src, outputs in (data.get("connections") or {}).items():
            assert src in names, f"Missing source node {src} in {fname}"
            for branch in outputs.get("main", []):
                for edge in branch:
                    assert edge["node"] in names, f"Missing target node {edge['node']} in {fname}"
