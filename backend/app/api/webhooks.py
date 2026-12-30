import hashlib
import hmac
import json
import logging
import time

from fastapi import APIRouter, HTTPException, Request

from app.config import settings
from app.db import pool

logger = logging.getLogger(__name__)

# event type -> (payload key, field holding the customer's number)
CAPTURED_EVENTS = {
    "whatsapp.inbound_message.received": ("whatsappInboundMessage", "from"),
    "whatsapp.smb.message.echoes": ("whatsappMessage", "to"),
}
router = APIRouter(tags=["webhooks"])


def parse_signature_header(header: str) -> tuple[str, str]:
    parts: dict[str, str] = {}
    for item in header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.strip()] = v.strip()
    return parts.get("t", ""), parts.get("s", "")


def valid(
    raw: bytes,
    header: str,
    secret: str | None = None,
    tolerance_seconds: int | None = None,
) -> bool:
    """
    Verify YCloud-Signature header (`t=<unix>,s=<hex>`) using HMAC-SHA256 over `t.<raw>`.
    Uses constant-time comparison and optional timestamp freshness check.
    """
    webhook_secret = settings.ycloud_webhook_secret if secret is None else secret
    if not webhook_secret or not header:
        return False

    timestamp, received_sig = parse_signature_header(header)
    if not timestamp or not received_sig:
        return False

    tol = (
        settings.ycloud_signature_tolerance_seconds
        if tolerance_seconds is None
        else tolerance_seconds
    )
    if tol > 0:
        try:
            ts_int = int(timestamp)
        except ValueError:
            return False
        if abs(int(time.time()) - ts_int) > tol:
            return False

    signed = timestamp.encode("utf-8") + b"." + raw
    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        signed,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(received_sig.encode("utf-8"), expected.encode("utf-8"))


def _digits(value: object) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def is_target_lead(event: dict) -> bool:
    """True only for a captured event type belonging to the configured lead."""
    if event.get("type") == "whatsapp.smb.history":
        # One message per event: inbound and outbound arrive under different keys.
        # Progress-only chunks carry neither and are ignored.
        spec = (
            ("whatsappInboundMessage", "from")
            if "whatsappInboundMessage" in event
            else ("whatsappMessage", "to")
        )
    else:
        spec = CAPTURED_EVENTS.get(event.get("type"))
    if not spec:
        return False
    key, phone_field = spec
    msg = event.get(key) or event.get("data")
    if not isinstance(msg, dict):
        return False

    target_phone = _digits(settings.target_lead_phone)
    if target_phone and _digits(msg.get(phone_field)) == target_phone:
        return True

    # Echoes carry no profile name, so name matching applies to inbound only.
    target_name = settings.target_lead_name.strip().casefold()
    if target_name and phone_field == "from":
        name = (msg.get("customerProfile") or {}).get("name")
        return str(name or "").strip().casefold() == target_name
    return False


@router.post("/webhooks/ycloud")
async def receive(request: Request) -> dict[str, str]:
    raw = await request.body()
    sig_header = request.headers.get("YCloud-Signature", "")
    if not valid(raw, sig_header):
        logger.warning("Rejected webhook with invalid YCloud-Signature")
        raise HTTPException(status_code=401, detail="Invalid signature")

    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(event, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    # Single-user lock: acknowledge and discard everything else without touching the DB.
    if not is_target_lead(event):
        return {"status": "ignored"}

    event_id = event.get("id")
    if not event_id:
        raise HTTPException(status_code=400, detail="Missing event id")

    # One atomic statement in autocommit = one DB round trip. Duplicate IDs are ignored.
    async with pool.connection() as conn:
        await conn.set_autocommit(True)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    WITH new AS (
                        INSERT INTO events (id, type, raw)
                        VALUES (%s, %s, %s::jsonb)
                        ON CONFLICT (id) DO NOTHING
                        RETURNING id
                    )
                    INSERT INTO jobs (type, payload)
                    SELECT 'route_event', jsonb_build_object('event_id', id) FROM new
                    """,
                    (str(event_id), event["type"], raw.decode("utf-8")),
                )
        finally:
            await conn.set_autocommit(False)

    return {"status": "ok"}
