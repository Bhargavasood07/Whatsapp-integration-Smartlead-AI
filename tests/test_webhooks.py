import hashlib
import hmac
import json
import time

from app.api.webhooks import is_target_lead, valid
from app.config import settings


def _sign(raw: bytes, secret: str, ts: int | None = None) -> str:
    timestamp = str(ts if ts is not None else int(time.time()))
    digest = hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("utf-8") + b"." + raw,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp},s={digest}"


def test_valid_signature_accepts_exact_raw_body():
    secret = "test_secret_123"
    raw = json.dumps({"id": "evt_1", "type": "whatsapp.inbound_message.received"}).encode("utf-8")
    header = _sign(raw, secret)
    assert valid(raw, header, secret=secret, tolerance_seconds=300) is True


def test_signature_rejects_tampered_body():
    secret = "test_secret_123"
    raw = b'{"id":"evt_1","type":"whatsapp.inbound_message.received"}'
    header = _sign(raw, secret)
    tampered = b'{"id": "evt_1", "type": "whatsapp.inbound_message.received"}'
    assert valid(tampered, header, secret=secret, tolerance_seconds=300) is False


def test_signature_rejects_missing_or_wrong_secret():
    raw = b'{"id":"evt_2"}'
    header = _sign(raw, "real_secret")
    assert valid(raw, "", secret="real_secret") is False
    assert valid(raw, header, secret="wrong_secret") is False


def test_signature_rejects_expired_timestamp():
    secret = "test_secret_123"
    raw = b'{"id":"evt_3"}'
    old_ts = int(time.time()) - 900
    header = _sign(raw, secret, ts=old_ts)
    assert valid(raw, header, secret=secret, tolerance_seconds=300) is False


def test_single_user_lock(monkeypatch):
    monkeypatch.setattr(settings, "target_lead_phone", "+91 98000-00101")
    monkeypatch.setattr(settings, "target_lead_name", "")
    inbound = "whatsapp.inbound_message.received"
    echo = "whatsapp.smb.message.echoes"

    def ev(kind, key, **msg):
        return {"type": kind, key: msg}

    assert is_target_lead(ev(inbound, "whatsappInboundMessage", **{"from": "+919800000101"}))
    assert is_target_lead(ev(echo, "whatsappMessage", to="919800000101"))
    assert is_target_lead(ev(echo, "whatsappSmbMessageEcho", to="+919800000101"))
    assert not is_target_lead(ev(echo, "whatsappMessage", to="+919800000102"))
    history = "whatsapp.smb.history"
    assert is_target_lead(ev(history, "whatsappMessage", to="+919800000101"))
    assert is_target_lead(ev(history, "whatsappInboundMessage", **{"from": "+919800000101"}))
    assert not is_target_lead(ev(history, "whatsappMessage", to="+919800000102"))
    assert not is_target_lead({"type": history, "progress": 40})
    assert not is_target_lead(ev("whatsapp.message.updated", "whatsappMessage", to="+919800000101"))

    monkeypatch.setattr(settings, "target_lead_phone", "")
    assert not is_target_lead(ev(inbound, "whatsappInboundMessage", **{"from": "+919800000101"}))
