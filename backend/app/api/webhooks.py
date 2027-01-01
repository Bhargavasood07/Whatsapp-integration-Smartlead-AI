import hashlib
import hmac
import json
import logging
import time
from fastapi import APIRouter, HTTPException, Request
from app.config import settings
from app.db import pool

logger = logging.getLogger(__name__)
CAPTURED_EVENTS = {
    "whatsapp.inbound_message.received": ("whatsappInboundMessage", "from"),
    "whatsapp.smb.message.echoes": ("whatsappMessage", "to"),
}
router = APIRouter(tags=["webhooks"])

def parse_signature_header(header: str) -> tuple[str, str]:
    parts = {}
    for item in header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.strip()] = v.strip()
    return parts.get("t", ""), parts.get("s", "")

def valid(raw: bytes, header: str, secret: str | None = None, tolerance_seconds: int | None = None) -> bool:
    webhook_secret = settings.ycloud_webhook_secret if secret is None else secret
    if not webhook_secret or not header:
        return False
    timestamp, received_sig = parse_signature_header(header)
    if not timestamp or not received_sig:
        return False
    tol = settings.ycloud_signature_tolerance_seconds if tolerance_seconds is None else tolerance_seconds
    if tol > 0:
        try:
            ts_int = int(timestamp)
        except ValueError:
            return False
        if abs(int(time.time()) - ts_int) > tol:
            return False
    signed = timestamp.encode("utf-8") + b"." + raw
    expected = hmac.new(webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(received_sig.encode("utf-8"), expected.encode("utf-8"))

def is_target_lead(event: dict) -> bool:
    """Accept all supported live WhatsApp events; no legacy single-contact filter."""
    spec = CAPTURED_EVENTS.get(event.get("type"))
    if not spec:
        return False
    key, _ = spec
    return isinstance(event.get(key) or event.get("data"), dict)

@router.post("/webhooks/ycloud")
async def receive(request: Request) -> dict[str, str]:
    raw = await request.body()
    if not valid(raw, request.headers.get("YCloud-Signature", "")):
        logger.warning("Rejected webhook with invalid YCloud-Signature")
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        event = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc
    if not isinstance(event, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    if not is_target_lead(event):
        return {"status": "ignored"}
    event_id = event.get("id")
    if not event_id:
        raise HTTPException(status_code=400, detail="Missing event id")
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """WITH new AS (
                     INSERT INTO events (id, type, raw) VALUES (%s, %s, %s::jsonb)
                     ON CONFLICT (id) DO NOTHING RETURNING id
                   )
                   INSERT INTO jobs (type, payload)
                   SELECT 'route_event', jsonb_build_object('event_id', id) FROM new""",
                (str(event_id), event["type"], raw.decode("utf-8")),
            )
        await conn.commit()
    return {"status": "ok"}
