import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["DATABASE_URL"] = f"sqlite:///{ROOT / 'test_smartlead.db'}"
os.environ["WHATSAPP_VERIFY_TOKEN"] = "verify_secret_test"
os.environ["WHATSAPP_APP_SECRET"] = "app_secret_test"
os.environ["DASHBOARD_USERNAME"] = "owner@omission.in"
os.environ["DASHBOARD_PASSWORD"] = "omission2026"
os.environ["JWT_SECRET"] = "jwt_test_secret_with_at_least_32_bytes_for_hs256"

from backend.app import Base, app, engine  # noqa: E402


def setup_function():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def teardown_module():
    engine.dispose()
    db_file = ROOT / "test_smartlead.db"
    if db_file.exists():
        db_file.unlink()


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/auth/login",
        json={"username": "owner@omission.in", "password": "omission2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_dashboard_and_health():
    client = TestClient(app)
    assert client.get("/").status_code == 200
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert h.json()["auto_replies"] is False


def test_auth_protects_api_routes():
    client = TestClient(app)
    assert client.get("/api/leads").status_code == 401
    assert client.get("/api/dashboard/summary").status_code == 401
    bad = client.post("/api/auth/login", json={"username": "owner@omission.in", "password": "wrong"})
    assert bad.status_code == 401
    headers = _auth_headers(client)
    assert client.get("/api/leads", headers=headers).status_code == 200


def test_meta_webhook_verification_handshake():
    client = TestClient(app)
    ok = client.get(
        "/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "verify_secret_test", "hub.challenge": "123456"},
    )
    assert ok.status_code == 200
    assert ok.text == "123456"

    bad = client.get(
        "/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "123456"},
    )
    assert bad.status_code == 403


def test_meta_webhook_signature_and_dedupe():
    client = TestClient(app)
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [{"wa_id": "919800001111", "profile": {"name": "Aarav Shah"}}],
                            "messages": [
                                {
                                    "from": "919800001111",
                                    "id": "wamid.abc123",
                                    "timestamp": "1767000000",
                                    "type": "text",
                                    "text": {"body": "Hi, please send price quotation for 50 gift boxes!"},
                                }
                            ],
                        }
                    }
                ]
            }
        ]
    }
    raw = json.dumps(payload).encode("utf-8")

    # Reject bad signature
    r_bad = client.post(
        "/webhooks/whatsapp",
        content=raw,
        headers={"X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert r_bad.status_code == 401

    sig = "sha256=" + hmac.new(b"app_secret_test", raw, hashlib.sha256).hexdigest()
    r_ok = client.post("/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig})
    assert r_ok.status_code == 200
    assert r_ok.json()["messages_saved"] == 1

    # Duplicate message ID ignored
    r_dup = client.post("/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig})
    assert r_dup.status_code == 200
    assert r_dup.json()["messages_saved"] == 0

    headers = _auth_headers(client)
    leads = client.get("/api/leads", headers=headers).json()
    assert len(leads) == 1
    assert leads[0]["category"] == "Hot"
    assert leads[0]["intent"] == "purchase_or_quote"
    assert "price" in leads[0]["keywords"]


def test_editable_remarks_followup_and_export_import():
    client = TestClient(app)
    headers = _auth_headers(client)

    cap = client.post(
        "/api/messages/capture",
        headers=headers,
        json={"phone": "+919800002222", "name": "Diya Patel", "direction": "inbound", "text": "Can you share catalog details?"},
    )
    assert cap.status_code == 200
    lead_id = cap.json()["lead"]["id"]
    assert cap.json()["lead"]["category"] == "Warm"

    # Add, edit, and delete remark
    added = client.post(
        f"/api/leads/{lead_id}/remarks",
        headers=headers,
        json={"text": "Initial call scheduled", "author": "owner"},
    )
    assert added.status_code == 200
    rid = added.json()["id"]

    edited = client.patch(
        f"/api/leads/{lead_id}/remarks/{rid}",
        headers=headers,
        json={"text": "Sent festive catalog on WhatsApp"},
    )
    assert edited.status_code == 200
    assert edited.json()["text"] == "Sent festive catalog on WhatsApp"

    # Update lead stage & follow-up status
    upd = client.patch(
        f"/api/leads/{lead_id}",
        headers=headers,
        json={"stage": "Negotiating", "follow_up_status": "scheduled", "assigned_to": "Bhargava"},
    )
    assert upd.status_code == 200
    assert upd.json()["lead"]["stage"] == "Negotiating"

    # Delete remark
    deleted = client.delete(f"/api/leads/{lead_id}/remarks/{rid}", headers=headers)
    assert deleted.status_code == 200

    # Import chat export
    imp = client.post(
        "/api/messages/import-export",
        headers=headers,
        json={
            "phone": "+919800003333",
            "owner_name": "O-Mission Crafting",
            "export_text": "12/12/2026, 10:15 am - Client: Urgent order for 25 wedding boxes\n12/12/2026, 10:18 am - O-Mission Crafting: Thanks, sharing details!",
        },
    )
    assert imp.status_code == 200
    assert imp.json()["messages_imported"] == 2


def test_coexistence_echoes_history_state_sync_direction_and_timeline(monkeypatch):
    monkeypatch.setenv("WHATSAPP_BUSINESS_NUMBER", "+919800000000")
    client = TestClient(app)
    headers = _auth_headers(client)

    # 1. Contact sync + inbound message + manual phone app echo in chronological order
    payload_live_and_echo = {
        "id": "evt_coex_1",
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
                                    "contact": {
                                        "full_name": "Kavita Mehta",
                                        "phone_number": "919811112222",
                                    },
                                }
                            ]
                        },
                    },
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"display_phone_number": "919800000000"},
                            "messages": [
                                {
                                    "from": "919811112222",
                                    "id": "wamid.in_live_1",
                                    "timestamp": "1767000200",
                                    "type": "text",
                                    "text": {"body": "Urgent! Need price for 40 custom hampers."},
                                }
                            ],
                        },
                    },
                    {
                        "field": "smb_message_echoes",
                        "value": {
                            "metadata": {"display_phone_number": "919800000000"},
                            "smb_message_echoes": [
                                {
                                    "from": "919800000000",
                                    "to": "+919811112222",
                                    "id": "wamid.echo_out_1",
                                    "timestamp": "1767000300",
                                    "type": "text",
                                    "text": {"body": "Sharing options from WhatsApp Business app now!"},
                                }
                            ],
                        },
                    },
                ]
            }
        ],
    }
    raw1 = json.dumps(payload_live_and_echo).encode("utf-8")
    sig1 = "sha256=" + hmac.new(b"app_secret_test", raw1, hashlib.sha256).hexdigest()
    r1 = client.post("/webhooks/whatsapp", content=raw1, headers={"X-Hub-Signature-256": sig1})
    assert r1.status_code == 200
    assert r1.json()["inbound_saved"] == 1
    assert r1.json()["echoes_saved"] == 1
    assert r1.json()["contacts_synced"] == 1

    # Duplicate event replay must be ignored
    r1_dup = client.post("/webhooks/whatsapp", content=raw1, headers={"X-Hub-Signature-256": sig1})
    assert r1_dup.status_code == 200
    assert r1_dup.json()["duplicate_event"] is True
    assert r1_dup.json()["messages_saved"] == 0

    # 2. Older historical chunk arrives AFTER live messages + skips group @g.us chats
    payload_history = {
        "id": "evt_coex_hist_1",
        "entry": [
            {
                "changes": [
                    {
                        "field": "history",
                        "value": {
                            "metadata": {"display_phone_number": "919800000000"},
                            "history": [
                                {
                                    "threads": [
                                        {
                                            "id": "919811112222",
                                            "messages": [
                                                {
                                                    "id": "wamid.hist_in_0",
                                                    "from": "919811112222",
                                                    "to": "919800000000",
                                                    "timestamp": "1766900100",
                                                    "type": "text",
                                                    "text": {"body": "Hi, do you make wedding boxes?"},
                                                },
                                                {
                                                    "id": "wamid.hist_out_0",
                                                    "from": "919800000000",
                                                    "to": "919811112222",
                                                    "timestamp": "1766900200",
                                                    "type": "text",
                                                    "text": {"body": "Yes! We customize bulk orders."},
                                                },
                                            ],
                                        },
                                        {
                                            "id": "1203630000000@g.us",
                                            "messages": [
                                                {
                                                    "id": "wamid.grp_skip",
                                                    "from": "1203630000000@g.us",
                                                    "timestamp": "1766900250",
                                                    "type": "text",
                                                    "text": {"body": "Group msg should be skipped"},
                                                }
                                            ],
                                        },
                                    ]
                                }
                            ],
                        },
                    }
                ]
            }
        ],
    }
    raw2 = json.dumps(payload_history).encode("utf-8")
    sig2 = "sha256=" + hmac.new(b"app_secret_test", raw2, hashlib.sha256).hexdigest()
    r2 = client.post("/webhooks/whatsapp", content=raw2, headers={"X-Hub-Signature-256": sig2})
    assert r2.status_code == 200
    assert r2.json()["history_saved"] == 2

    # Same customer grouped into single lead (+919811112222) with chronological timeline order
    leads = client.get("/api/leads", headers=headers).json()
    assert len(leads) == 1
    assert leads[0]["name"] == "Kavita Mehta"
    detail = client.get(f"/api/leads/{leads[0]['id']}", headers=headers).json()
    msgs = detail["messages"]
    assert len(msgs) == 4
    assert [m["direction"] for m in msgs] == ["inbound", "outbound", "inbound", "outbound"]
    assert [m["source"] for m in msgs] == ["smb_history", "smb_history", "cloud_inbound", "smb_echo"]
    assert msgs[0]["body"] == "Hi, do you make wedding boxes?"
    assert msgs[3]["body"] == "Sharing options from WhatsApp Business app now!"

    # Coexistence status & simulation endpoint
    st = client.get("/api/coexistence/status", headers=headers)
    assert st.status_code == 200
    st_json = st.json()
    assert st_json["requires_embedded_signup"] is True
    assert st_json["counts"]["smb_echo"] == 1
    assert st_json["counts"]["smb_history"] == 2

    sim = client.post(
        "/api/coexistence/simulate",
        headers=headers,
        json={"scenario": "full_demo", "phone": "+919855509876", "name": "Dev Mehta"},
    )
    assert sim.status_code == 200
    assert sim.json()["simulation"]["messages_saved"] == 4
    assert len(sim.json()["lead"]["messages"]) == 4
    assert sim.json()["lead"]["urgency"] == "high"
    assert sim.json()["lead"]["last_manual_reply"]


def test_ycloud_webhook_single_user_lock_and_privacy_api(monkeypatch):
    import time

    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", "whsec_yc_merged")
    monkeypatch.setenv("WHATSAPP_BUSINESS_NUMBER", "+919800000000")
    monkeypatch.setenv("SINGLE_USER_LOCK_ENABLED", "true")
    monkeypatch.setenv("TARGET_LEAD_PHONE", "+919877776666")
    monkeypatch.setenv("TARGET_LEAD_NAME", "")

    client = TestClient(app)
    headers = _auth_headers(client)

    # 1. Blocked non-target contact when Single-User Lock is ON
    other_ev = {
        "id": "evt_yc_other",
        "type": "whatsapp.inbound_message.received",
        "whatsappInboundMessage": {
            "id": "wamid.other.1",
            "from": "+919812345678",
            "customerProfile": {"name": "Other User"},
            "type": "text",
            "text": {"body": "Price please?"},
        },
    }
    raw_other = json.dumps(other_ev).encode("utf-8")
    ts = str(int(time.time()))
    sig_other = hmac.new(b"whsec_yc_merged", f"{ts}.".encode() + raw_other, hashlib.sha256).hexdigest()
    r_ignored = client.post("/webhooks/ycloud", content=raw_other, headers={"YCloud-Signature": f"t={ts},s={sig_other}"})
    assert r_ignored.status_code == 200
    assert r_ignored.json()["messages_saved"] == 0

    # 2. Allowed target contact inbound + phone echo via YCloud Coexistence
    in_ev = {
        "id": "evt_yc_target_in",
        "type": "whatsapp.inbound_message.received",
        "whatsappInboundMessage": {
            "id": "wamid.yc.in.1",
            "from": "+919877776666",
            "customerProfile": {"name": "Pooja Sharma"},
            "type": "text",
            "text": {"body": "Urgent! Want to order 30 custom hampers."},
        },
    }
    raw_in = json.dumps(in_ev).encode("utf-8")
    sig_in = hmac.new(b"whsec_yc_merged", f"{ts}.".encode() + raw_in, hashlib.sha256).hexdigest()
    r_in = client.post("/webhooks/ycloud", content=raw_in, headers={"YCloud-Signature": f"t={ts},s={sig_in}"})
    assert r_in.status_code == 200
    assert r_in.json()["inbound_saved"] == 1

    echo_ev = {
        "id": "evt_yc_target_echo",
        "type": "whatsapp.smb.message.echoes",
        "whatsappMessage": {
            "id": "wamid.yc.echo.1",
            "to": "919877776666",
            "type": "text",
            "text": {"body": "Shared pricing from WhatsApp Business app!"},
        },
    }
    raw_echo = json.dumps(echo_ev).encode("utf-8")
    sig_echo = hmac.new(b"whsec_yc_merged", f"{ts}.".encode() + raw_echo, hashlib.sha256).hexdigest()
    r_echo = client.post("/webhooks/ycloud", content=raw_echo, headers={"YCloud-Signature": f"t={ts},s={sig_echo}"})
    assert r_echo.status_code == 200
    assert r_echo.json()["echoes_saved"] == 1

    leads = client.get("/api/leads", headers=headers).json()
    assert len(leads) == 1
    assert leads[0]["phone"] == "+919877776666"
    assert leads[0]["urgency"] == "high"
    assert leads[0]["last_manual_reply"] == "Shared pricing from WhatsApp Business app!"

    # Bad signature returns 401
    r_bad = client.post("/webhooks/ycloud", content=raw_in, headers={"YCloud-Signature": f"t={ts},s=bad"})
    assert r_bad.status_code == 401
