import asyncio
import sqlite3
import uuid

from fastapi.testclient import TestClient

from app.auth import create_access_token
from app.config import settings
from app.db_sqlite import SQLitePool
from app.logging_utils import mask_pii
from app.main import app


def test_paused_chat_preserves_existing_data_and_different_order_splits_row(tmp_path, monkeypatch):
    from app.db import pool
    import app.services.sheets as sheets_mod

    db_file = tmp_path / "multi_order_pause.db"
    snap_dir = tmp_path / "snapshots"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "local_demo_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "n8n_webhook_secret", "n8n_multi_secret")
    monkeypatch.setattr(settings, "openwa_webhook_secret", "owa_multi_secret")
    monkeypatch.setattr(settings, "openwa_api_key", "")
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
        # 1. Customer places Order #1 (Wedding Gift Hampers)
        r1 = client.post(
            "/integrations/sheets/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_multi_secret"},
            json={
                "phone": "+919810010010",
                "sender_name": "Karan Mehta",
                "message": "Need 50 luxury wedding gift hampers for Mehta Weddings at ₹650/box due 25 Feb via BlueDart.",
                "message_id": "order_1_msg",
            },
        )
        assert r1.status_code == 200
        lead_1_id = r1.json()["lead_id"]

        # Owner curates stage & notes on Order #1, then pauses the chat
        p_upd = client.patch(
            f"/leads/{lead_1_id}",
            headers=headers,
            json={"stage": "Negotiating", "notes": "Confirmed sample approval; waiting on final advance"},
        )
        assert p_upd.status_code == 200

        chats = client.get("/chats", headers=headers).json()["items"]
        karan_chat = next(c for c in chats if c["phone"] == "+919810010010")
        p_pause = client.post(f"/chats/{karan_chat['id']}/pause", headers=headers, json={"hours": 12})
        assert p_pause.status_code == 200

        # 2. Same chat receives continuation message while paused -> MUST keep all existing Order #1 data
        cont = client.post(
            "/webhooks/openwa?secret=owa_multi_secret",
            json={
                "event": "message.received",
                "sessionId": "test-sess",
                "data": {
                    "id": "paused_cont_1",
                    "from": "919810010010@c.us",
                    "chatId": "919810010010@c.us",
                    "body": "Ok sir, please share final invoice copy whenever ready.",
                    "type": "text",
                    "fromMe": False,
                    "contact": {"pushName": "Karan Mehta"},
                },
            },
        )
        assert cont.status_code == 200

        leads_after_pause = [
            l for l in client.get("/leads", headers=headers).json()["items"] if l["phone"] == "+919810010010"
        ]
        assert len(leads_after_pause) == 1
        assert leads_after_pause[0]["id"] == lead_1_id
        assert leads_after_pause[0]["stage"] == "Negotiating"
        assert leads_after_pause[0]["quantity"] == "50 hampers"
        assert leads_after_pause[0]["rate"] == "₹650/box"
        assert "Confirmed sample approval" in (leads_after_pause[0]["notes"] or "")
        assert leads_after_pause[0]["bot_paused_until"] is not None

        # 3. Same paused customer sends a DIFFERENT order -> MUST immediately create Order #2 in a separate row!
        diff_ord = client.post(
            "/webhooks/openwa?secret=owa_multi_secret",
            json={
                "event": "message.received",
                "sessionId": "test-sess",
                "data": {
                    "id": "order_2_msg",
                    "from": "919810010010@c.us",
                    "chatId": "919810010010@c.us",
                    "body": "Also separate order: need 120 custom printed T-shirts for staff at ₹250/pc due Monday via DTDC.",
                    "type": "text",
                    "fromMe": False,
                    "contact": {"pushName": "Karan Mehta"},
                },
            },
        )
        assert diff_ord.status_code == 200

        # Also test same-service but explicitly separate order quantity/specs creates Order #3 row!
        diff_same_cat = client.post(
            "/integrations/sheets/n8n-ingest",
            headers={"X-N8N-Secret": "n8n_multi_secret"},
            json={
                "phone": "+919810010010",
                "sender_name": "Karan Mehta",
                "message": "Another order: need 200 kraft wedding gift hampers due 15 Mar via Delhivery at ₹400/box.",
                "message_id": "order_3_msg",
            },
        )
        assert diff_same_cat.status_code == 200
        assert diff_same_cat.json()["order_action"] == "created_new_order"
        assert diff_same_cat.json()["order_number"] == 3

        karan_orders = sorted(
            [l for l in client.get("/leads", headers=headers).json()["items"] if l["phone"] == "+919810010010"],
            key=lambda x: x["order_number"],
        )
        assert len(karan_orders) == 3
        assert karan_orders[0]["order_number"] == 1
        assert karan_orders[0]["stage"] == "Negotiating"
        assert karan_orders[0]["quantity"] == "50 hampers"
        assert "Order #1" in karan_orders[0]["order_label"]

        assert karan_orders[1]["order_number"] == 2
        assert "T-Shirt" in (karan_orders[1]["service_needed"] or "")
        assert karan_orders[1]["delivery_through"] == "DTDC Courier"
        assert "Order #2" in karan_orders[1]["order_label"]

        assert karan_orders[2]["order_number"] == 3
        assert karan_orders[2]["quantity"] == "200 hampers"
        assert karan_orders[2]["delivery_through"] == "Delhivery"
        assert "Order #3" in karan_orders[2]["order_label"]

        # Messages inbox must NOT duplicate messages when 3 order rows exist for same contact
        inbox_msgs = [
            m
            for m in client.get("/chats/messages/inbox", headers=headers).json()["items"]
            if m["phone_number"] == "+919810010010"
        ]
        msg_ids = [m["message_id"] for m in inbox_msgs]
        assert len(msg_ids) == len(set(msg_ids)) == 4

        # Editing Order #2 must NOT touch Order #1
        p2 = client.patch(
            f"/leads/{karan_orders[1]['id']}",
            headers=headers,
            json={"stage": "Converted", "notes": "T-shirt advance received"},
        )
        assert p2.status_code == 200
        refreshed = {
            l["order_number"]: l
            for l in client.get("/leads", headers=headers).json()["items"]
            if l["phone"] == "+919810010010"
        }
        assert refreshed[1]["stage"] == "Negotiating"
        assert refreshed[2]["stage"] == "Converted"

        # Google Sheet live feed includes all 3 rows with distinct Order List labels
        feed = client.get("/integrations/sheets/feed", headers=headers).json()
        ol_idx = feed["lead_headers"].index("Order List")
        ph_idx = feed["lead_headers"].index("Phone Number")
        feed_labels = [r[ol_idx] for r in feed["lead_rows"] if r[ph_idx] == "+919810010010"]
        assert len(feed_labels) == 3
        assert any(lbl.startswith("Order #1") for lbl in feed_labels)
        assert any(lbl.startswith("Order #2") for lbl in feed_labels)
        assert any(lbl.startswith("Order #3") for lbl in feed_labels)


def test_sqlite_legacy_unique_contact_id_migrates_safely(tmp_path):
    legacy_db = tmp_path / "legacy_unique.db"
    raw = sqlite3.connect(str(legacy_db))
    raw.executescript(
        """
        CREATE TABLE contacts (
            id TEXT PRIMARY KEY,
            phone TEXT NOT NULL UNIQUE,
            name TEXT,
            opted_out INTEGER NOT NULL DEFAULT 0,
            opted_in_marketing INTEGER NOT NULL DEFAULT 0,
            bot_paused_until TEXT,
            last_inbound_at TEXT,
            created_at TEXT NOT NULL DEFAULT '2027-01-01T00:00:00Z',
            updated_at TEXT NOT NULL DEFAULT '2027-01-01T00:00:00Z'
        );
        CREATE TABLE leads (
            id TEXT PRIMARY KEY,
            contact_id TEXT NOT NULL UNIQUE REFERENCES contacts (id) ON DELETE CASCADE,
            source TEXT NOT NULL DEFAULT 'whatsapp',
            score TEXT NOT NULL DEFAULT 'Cold',
            stage TEXT NOT NULL DEFAULT 'Interested',
            product_interest TEXT,
            quantity TEXT,
            target_date TEXT,
            latest_intent TEXT,
            latest_sentiment TEXT DEFAULT 'neutral',
            keywords TEXT NOT NULL DEFAULT '[]',
            message_count INTEGER NOT NULL DEFAULT 0,
            inbound_count INTEGER NOT NULL DEFAULT 0,
            outbound_count INTEGER NOT NULL DEFAULT 0,
            last_interaction_at TEXT,
            followup_status TEXT NOT NULL DEFAULT 'pending',
            followup_plan TEXT NOT NULL DEFAULT 'Long-Term Nurturing',
            notes TEXT,
            next_followup_at TEXT,
            last_synced_at TEXT,
            created_at TEXT NOT NULL DEFAULT '2027-01-01T00:00:00Z',
            updated_at TEXT NOT NULL DEFAULT '2027-01-01T00:00:00Z'
        );
        CREATE TABLE messages (
            id TEXT PRIMARY KEY,
            wamid TEXT UNIQUE,
            contact_id TEXT NOT NULL,
            direction TEXT NOT NULL,
            source TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            raw_type TEXT NOT NULL DEFAULT 'text',
            delivery_status TEXT,
            sent_at TEXT NOT NULL DEFAULT '2027-01-01T00:00:00Z',
            created_at TEXT NOT NULL DEFAULT '2027-01-01T00:00:00Z'
        );
        CREATE TABLE text_analyses (
            id TEXT PRIMARY KEY,
            message_id TEXT,
            contact_id TEXT NOT NULL
        );
        """
    )
    cid = str(uuid.uuid4())
    lid = str(uuid.uuid4())
    raw.execute("INSERT INTO contacts (id, phone, name) VALUES (?, '+919800001234', 'Legacy Client')", (cid,))
    raw.execute(
        "INSERT INTO leads (id, contact_id, score, product_interest, quantity) VALUES (?, ?, 'Hot', 'Gift Boxes', '40 boxes')",
        (lid, cid),
    )
    raw.commit()
    raw.close()

    sqlite_pool = SQLitePool(str(legacy_db))
    sqlite_pool.open_sync()

    async def _verify() -> None:
        from app.services.order_router import upsert_contact_order_lead

        async with sqlite_pool.connection() as conn:
            res = await upsert_contact_order_lead(
                conn,
                contact_id=cid,
                score="Warm",
                product_interest="Custom Apparel & Merchandise",
                service_needed="Custom Apparel & Merchandise",
                quantity="100 shirts",
                message_text="New order 100 shirts",
            )
            await conn.commit()
            assert res["action"] == "created_new_order"
            assert res["order_number"] == 2
            async with conn.cursor() as cur:
                await cur.execute("SELECT id, order_number FROM leads WHERE contact_id = %s ORDER BY order_number", (cid,))
                rows = await cur.fetchall()
            assert [r["order_number"] for r in rows] == [1, 2]
            assert rows[0]["id"] == lid

    asyncio.run(_verify())
    sqlite_pool.close_sync()


def test_worker_log_pii_privacy_masking():
    masked = mask_pii("Customer +919810010010 (owner@omission.in) ordered to pin 110001")
    assert "9810010010" not in masked
    assert "owner@omission.in" not in masked
    assert "110001" not in masked
    assert "[PHONE]" in masked and "[EMAIL]" in masked and "[PIN]" in masked
