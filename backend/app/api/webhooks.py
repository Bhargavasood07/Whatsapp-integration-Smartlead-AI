import hashlib
import hmac
import json
import logging
import time
import uuid

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.config import settings
from app.db import pool

logger = logging.getLogger(__name__)

# event type -> (payload key(s), field holding the customer's number)
CAPTURED_EVENTS = {
    "whatsapp.inbound_message.received": (("whatsappInboundMessage",), "from"),
    "whatsapp.smb.message.echoes": (("whatsappSmbMessageEcho", "whatsappMessage"), "to"),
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
    """True only for a captured event type belonging to the configured single target lead."""
    if event.get("type") == "whatsapp.smb.history":
        if "whatsappInboundMessage" in event:
            spec: tuple[tuple[str, ...], str] | None = (("whatsappInboundMessage",), "from")
        elif "whatsappMessage" in event:
            spec = (("whatsappMessage",), "to")
        else:
            # Also support batched Meta history threads when every thread belongs to target lead
            hist = event.get("whatsappSmbHistory") or event.get("history") or {}
            threads = hist.get("threads") or []
            target_phone = _digits(settings.target_lead_phone)
            if not target_phone or not threads:
                return False
            return any(
                _digits(m.get("from")) == target_phone or _digits(m.get("to")) == target_phone
                for t in threads
                for m in (t.get("messages") or [])
            )
    else:
        spec = CAPTURED_EVENTS.get(event.get("type"))
    if not spec:
        return False

    keys, phone_field = spec
    msg = None
    for k in keys:
        if isinstance(event.get(k), dict):
            msg = event[k]
            break
    if msg is None and isinstance(event.get("data"), dict):
        msg = event["data"]
    if not isinstance(msg, dict):
        return False

    target_phone = _digits(settings.target_lead_phone)
    if target_phone and _digits(msg.get(phone_field)) == target_phone:
        return True

    target_name = settings.target_lead_name.strip().casefold()
    if target_name and phone_field == "from":
        name = (msg.get("customerProfile") or {}).get("name")
        return str(name or "").strip().casefold() == target_name
    return False


def _single_user_lock_active() -> bool:
    return bool(
        settings.single_user_lock_enabled
        or settings.target_lead_phone.strip()
        or settings.target_lead_name.strip()
    )


async def _enqueue_event(event_id: str, event_type: str, raw_payload: str) -> None:
    """Store raw event and enqueue worker job atomically; duplicate event IDs are ignored."""
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            if pool.dialect == "sqlite":
                await cur.execute(
                    """
                    INSERT INTO events (id, type, raw)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (event_id, event_type, raw_payload),
                )
                if cur.rowcount:
                    await cur.execute(
                        "INSERT INTO jobs (type, payload) VALUES ('route_event', %s)",
                        (json.dumps({"event_id": event_id}),),
                    )
            else:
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
                    (event_id, event_type, raw_payload),
                )
        await conn.commit()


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

    if _single_user_lock_active() and not is_target_lead(event):
        return {"status": "ignored"}

    event_id = event.get("id")
    event_type = event.get("type")
    if not event_id or not event_type:
        raise HTTPException(status_code=400, detail="Missing event id or type")

    await _enqueue_event(str(event_id), str(event_type), raw.decode("utf-8"))
    return {"status": "ok"}


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def verify_meta_webhook(
    mode: str | None = Query(default=None, alias="hub.mode"),
    token: str | None = Query(default=None, alias="hub.verify_token"),
    challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> str:
    """Meta Cloud API webhook verification handshake."""
    if (
        mode == "subscribe"
        and settings.whatsapp_verify_token
        and hmac.compare_digest(token or "", settings.whatsapp_verify_token)
    ):
        return challenge or ""
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@router.post("/webhooks/whatsapp")
async def receive_meta_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None),
) -> dict[str, object]:
    """Receive direct Meta WhatsApp Cloud API messages, echoes, history & state sync."""
    raw = await request.body()
    if settings.whatsapp_app_secret:
        expected = "sha256=" + hmac.new(
            settings.whatsapp_app_secret.encode("utf-8"),
            raw,
            hashlib.sha256,
        ).hexdigest()
        if not x_hub_signature_256 or not hmac.compare_digest(expected, x_hub_signature_256):
            raise HTTPException(status_code=401, detail="Invalid Meta signature")

    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    biz_digits = "".join(ch for ch in (settings.wa_business_number or "") if ch.isdigit())
    queued = 0
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            field = str(change.get("field") or "")
            value = change.get("value", {})
            meta_digits = "".join(
                ch
                for ch in str((value.get("metadata") or {}).get("display_phone_number") or "")
                if ch.isdigit()
            )
            contacts = {
                "".join(ch for ch in str(c.get("wa_id") or "") if ch.isdigit()): c.get("profile", {}).get("name")
                for c in value.get("contacts", [])
            }

            for item in value.get("messages", []):
                wamid = item.get("id") or f"meta_{uuid.uuid4().hex[:12]}"
                from_num = str(item.get("from") or "")
                from_digits = "".join(ch for ch in from_num if ch.isdigit())
                to_num = str(item.get("to") or "")
                is_business_sender = bool(
                    from_digits and from_digits in {d for d in (biz_digits, meta_digits) if d}
                )
                if is_business_sender and to_num:
                    normalized = {
                        "id": f"meta:{wamid}",
                        "type": "whatsapp.smb.message.echoes",
                        "whatsappSmbMessageEcho": {
                            "id": wamid,
                            "from": from_num if from_num.startswith("+") else f"+{from_digits}",
                            "to": to_num if to_num.startswith("+") else f"+{''.join(c for c in to_num if c.isdigit())}",
                            "type": item.get("type", "text"),
                            "text": item.get("text") or {},
                            "timestamp": item.get("timestamp"),
                        },
                    }
                else:
                    normalized = {
                        "id": f"meta:{wamid}",
                        "type": "whatsapp.inbound_message.received",
                        "whatsappInboundMessage": {
                            "id": wamid,
                            "from": from_num if from_num.startswith("+") else (f"+{from_digits}" if from_digits else from_num),
                            "customerProfile": {"name": contacts.get(from_digits)},
                            "type": item.get("type", "text"),
                            "text": item.get("text") or {},
                            "timestamp": item.get("timestamp"),
                        },
                    }
                await _enqueue_event(normalized["id"], normalized["type"], json.dumps(normalized))
                queued += 1

            for echo in value.get("smb_message_echoes", []):
                wamid = echo.get("id") or f"meta_echo_{uuid.uuid4().hex[:12]}"
                to_num = str(echo.get("to") or "")
                to_digits = "".join(ch for ch in to_num if ch.isdigit())
                normalized = {
                    "id": f"meta:{wamid}",
                    "type": "whatsapp.smb.message.echoes",
                    "whatsappSmbMessageEcho": {
                        "id": wamid,
                        "to": to_num if to_num.startswith("+") else (f"+{to_digits}" if to_digits else to_num),
                        "type": echo.get("type", "text"),
                        "text": echo.get("text") or {},
                        "timestamp": echo.get("timestamp"),
                    },
                }
                await _enqueue_event(normalized["id"], normalized["type"], json.dumps(normalized))
                queued += 1

            history_chunks = list(value.get("history") or [])
            if not history_chunks and (field == "history" or value.get("threads")):
                history_chunks = [value]
            for chunk in history_chunks:
                hist_hash = hashlib.sha256(
                    json.dumps(chunk, sort_keys=True).encode("utf-8")
                ).hexdigest()[:20]
                normalized = {
                    "id": f"meta_hist:{hist_hash}",
                    "type": "whatsapp.smb.history",
                    "whatsappSmbHistory": chunk,
                    "businessNumber": (
                        f"+{meta_digits}" if meta_digits else settings.wa_business_number
                    ),
                }
                await _enqueue_event(normalized["id"], normalized["type"], json.dumps(normalized))
                queued += 1

            state_items = list(value.get("state_sync") or [])
            if state_items or field == "smb_app_state_sync":
                sync_payload = {"stateSync": state_items or list(value.get("contacts") or [])}
                sync_hash = hashlib.sha256(
                    json.dumps(sync_payload, sort_keys=True).encode("utf-8")
                ).hexdigest()[:20]
                normalized = {
                    "id": f"meta_sync:{sync_hash}",
                    "type": "whatsapp.smb.app.state.sync",
                    "whatsappSmbAppStateSync": sync_payload,
                }
                await _enqueue_event(normalized["id"], normalized["type"], json.dumps(normalized))
                queued += 1

    return {"status": "ok", "events_queued": queued}
