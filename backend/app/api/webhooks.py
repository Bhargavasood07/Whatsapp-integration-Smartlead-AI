from contextlib import nullcontext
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
from app.services.openwa import extract_phone_from_openwa
from app.services.openwa_sync import choose_best_customer_name, resolve_openwa_identity
from app.services.sheets import fast_inline_ingest_message
from app.services.whapi import extract_phone_from_whapi
from app.services.workspaces import (
    bind_workspace,
    resolve_workspace_for_webhook,
    workspace_setting,
)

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
            ws_email = ""
            if pool.is_open and meta_digits:
                try:
                    async with pool.connection() as conn:
                        ws_row = await resolve_workspace_for_webhook(conn, business_phone=f"+{meta_digits}")
                        ws_email = str((ws_row or {}).get("email") or "")
                except Exception:
                    ws_email = ""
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
                if ws_email:
                    normalized["workspace_email"] = ws_email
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


def _normalize_whapi_message(item: dict) -> dict | None:
    """Convert a Whapi.Cloud `messages[]` item into a normalized SmartLead event."""
    if not isinstance(item, dict):
        return None
    chat_id = str(item.get("chat_id") or "")
    from_raw = str(item.get("from") or "")
    if any(suffix in chat_id or suffix in from_raw for suffix in ("@g.us", "@broadcast", "@newsletter")):
        return None

    from_me = bool(item.get("from_me", False))
    wamid = str(item.get("id") or f"whapi_{uuid.uuid4().hex[:12]}")
    raw_type = str(item.get("type") or "text").lower()
    if raw_type in ("voice", "ptt"):
        norm_type = "audio"
    else:
        norm_type = raw_type

    text_field = item.get("text")
    if isinstance(text_field, dict):
        text_obj = text_field
    elif isinstance(text_field, str):
        text_obj = {"body": text_field}
    elif item.get("body") is not None:
        text_obj = {"body": str(item.get("body"))}
    else:
        text_obj = {}

    payload_body: dict[str, object] = {
        "id": wamid,
        "type": norm_type,
        "text": text_obj,
        "timestamp": item.get("timestamp"),
    }
    for media_key in ("image", "document", "video", "audio"):
        if isinstance(item.get(media_key), dict):
            payload_body[media_key] = item[media_key]

    if from_me:
        to_phone = extract_phone_from_whapi(chat_id or str(item.get("to") or ""))
        if not to_phone:
            return None
        payload_body["to"] = to_phone
        if settings.wa_business_number:
            payload_body["from"] = settings.wa_business_number
        return {
            "id": f"whapi:{wamid}",
            "type": "whatsapp.smb.message.echoes",
            "source_provider": "whapi",
            "whatsappSmbMessageEcho": payload_body,
        }

    from_phone = extract_phone_from_whapi(from_raw or chat_id)
    if not from_phone:
        return None
    payload_body["from"] = from_phone
    sender_name = item.get("from_name") or item.get("pushname") or item.get("name")
    payload_body["customerProfile"] = {"name": sender_name}
    return {
        "id": f"whapi:{wamid}",
        "type": "whatsapp.inbound_message.received",
        "source_provider": "whapi",
        "whatsappInboundMessage": payload_body,
    }


@router.post("/webhooks/whapi")
async def receive_whapi_webhook(
    request: Request,
    secret: str | None = Query(default=None),
    x_whapi_secret: str | None = Header(default=None),
) -> dict[str, object]:
    """Receive Whapi.Cloud webhook messages (no Meta Business verification required)."""
    if settings.whapi_webhook_secret:
        provided = (x_whapi_secret or secret or "").strip()
        if not provided or not hmac.compare_digest(provided, settings.whapi_webhook_secret):
            logger.warning("Rejected Whapi webhook with invalid secret")
            raise HTTPException(status_code=401, detail="Invalid Whapi webhook secret")

    try:
        payload = json.loads(await request.body() or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    raw_messages = payload.get("messages")
    if isinstance(raw_messages, list):
        items = raw_messages
    elif isinstance(payload.get("message"), dict):
        items = [payload["message"]]
    elif payload.get("from") or payload.get("chat_id"):
        items = [payload]
    else:
        items = []

    queued = 0
    ignored_groups = 0
    for item in items:
        if isinstance(item, dict) and any(
            s in str(item.get("chat_id") or "") or s in str(item.get("from") or "")
            for s in ("@g.us", "@broadcast", "@newsletter")
        ):
            ignored_groups += 1
            continue
        normalized = _normalize_whapi_message(item)
        if not normalized:
            continue
        if _single_user_lock_active() and not is_target_lead(normalized):
            continue
        await _enqueue_event(normalized["id"], normalized["type"], json.dumps(normalized))
        queued += 1

    return {"status": "ok", "events_queued": queued, "ignored_groups": ignored_groups}


def verify_openwa_signature(raw_body: bytes, signature: str | None, secret: str) -> bool:
    """Verify OpenWA `X-OpenWA-Signature: sha256=<hex>` HMAC over raw JSON body bytes."""
    if not secret:
        return True
    if not signature:
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(signature.strip(), expected)


def _normalize_openwa_delivery(delivery: dict) -> dict | None:
    """Convert an OpenWA webhook delivery (`message.received` / `message.sent`) into a SmartLead event."""
    if not isinstance(delivery, dict):
        return None
    event_name = str(delivery.get("event") or "message.received").strip().lower()
    if event_name not in ("message.received", "message.sent"):
        return None

    data = delivery.get("data") if isinstance(delivery.get("data"), dict) else delivery
    chat_id = str(data.get("chatId") or data.get("chat_id") or "")
    from_raw = str(data.get("from") or "")
    if (
        data.get("isGroup")
        or data.get("isStatusBroadcast")
        or any(s in chat_id or s in from_raw for s in ("@g.us", "@broadcast", "@newsletter"))
    ):
        return None

    from_me = (event_name == "message.sent") or bool(data.get("fromMe"))
    msg_id = str(data.get("id") or delivery.get("idempotencyKey") or f"openwa_{uuid.uuid4().hex[:12]}")
    raw_type = str(data.get("type") or "text").lower()
    norm_type = "audio" if raw_type in ("voice", "ptt") else raw_type
    body_text = str(data.get("body") or "")

    payload_body: dict[str, object] = {
        "id": msg_id,
        "type": norm_type if norm_type in ("text", "image", "document", "video", "audio") else "text",
        "text": {"body": body_text},
        "timestamp": data.get("timestamp") or delivery.get("timestamp"),
    }
    if norm_type in ("image", "document", "video"):
        payload_body[norm_type] = {"caption": body_text}

    sender_phone = data.get("senderPhone")
    if from_me:
        to_phone = extract_phone_from_openwa(chat_id or str(data.get("to") or ""), sender_phone)
        if not to_phone:
            return None
        payload_body["to"] = to_phone
        active_biz = str(workspace_setting("wa_business_number", "") or settings.wa_business_number or "")
        if active_biz:
            payload_body["from"] = active_biz
        return {
            "id": f"openwa:{msg_id}",
            "type": "whatsapp.smb.message.echoes",
            "source_provider": "openwa",
            "whatsappSmbMessageEcho": payload_body,
        }

    from_phone = extract_phone_from_openwa(from_raw or chat_id, sender_phone)
    if not from_phone:
        return None
    contact_obj = data.get("contact") if isinstance(data.get("contact"), dict) else {}
    sender_name = choose_best_customer_name(
        contact_obj.get("name"),
        contact_obj.get("shortName"),
        contact_obj.get("pushName"),
        data.get("pushName"),
        data.get("notifyName"),
        data.get("chatName"),
        phone=from_phone,
    )
    payload_body["from"] = from_phone
    payload_body["customerProfile"] = {"name": sender_name}
    return {
        "id": f"openwa:{msg_id}",
        "type": "whatsapp.inbound_message.received",
        "source_provider": "openwa",
        "whatsappInboundMessage": payload_body,
    }


async def _enrich_openwa_delivery(delivery: dict) -> tuple[dict, str | None]:
    """Resolve OpenWA `@lid` numbers & true customer names (excluding owner pushName on `fromMe`)."""
    event_name = str(delivery.get("event") or "message.received").strip().lower()
    if event_name not in ("message.received", "message.sent"):
        return delivery, None

    raw_data = delivery.get("data") if isinstance(delivery.get("data"), dict) else delivery
    data = dict(raw_data)
    from_me = (event_name == "message.sent") or bool(data.get("fromMe"))
    chat_id = str(data.get("chatId") or data.get("chat_id") or "")
    from_raw = str(data.get("from") or "")
    to_raw = str(data.get("to") or "")
    lookup_jid = (chat_id or to_raw) if from_me else (from_raw or chat_id)
    contact_obj = data.get("contact") if isinstance(data.get("contact"), dict) else {}
    name_hint = (
        None
        if from_me
        else (
            contact_obj.get("name")
            or contact_obj.get("pushName")
            or data.get("pushName")
            or data.get("notifyName")
        )
    )
    ident = await resolve_openwa_identity(
        lookup_jid,
        session_id=str(delivery.get("sessionId") or "") or None,
        phone_hint=str(data.get("senderPhone") or "") or None,
        name_hint=str(name_hint) if name_hint else None,
        chat_name_hint=str(data.get("chatName") or "") or None,
        is_outbound=from_me,
    )
    resolved_phone = str(ident.get("phone") or "").strip()
    resolved_name = ident.get("name")
    if resolved_phone.startswith("+") and not str(data.get("senderPhone") or "").strip():
        data["senderPhone"] = resolved_phone

    if from_me:
        data["contact"] = {"name": resolved_name} if resolved_name else {}
        data.pop("pushName", None)
        data.pop("notifyName", None)
    elif resolved_name:
        data["contact"] = {**contact_obj, "name": resolved_name}

    enriched = {**delivery, "data": data} if isinstance(delivery.get("data"), dict) else data
    return enriched, resolved_name


@router.post("/webhooks/openwa")
async def receive_openwa_webhook(
    request: Request,
    x_openwa_signature: str | None = Header(default=None),
    secret: str | None = Query(default=None),
) -> dict[str, object]:
    """Receive self-hosted OpenWA webhooks (`message.received`, `message.sent`, `session.status`)."""
    raw_body = await request.body()
    if settings.openwa_webhook_secret:
        sig_ok = verify_openwa_signature(raw_body, x_openwa_signature, settings.openwa_webhook_secret)
        query_ok = bool(secret and hmac.compare_digest(secret.strip(), settings.openwa_webhook_secret))
        if not sig_ok and not query_ok:
            logger.warning("Rejected OpenWA webhook with invalid signature")
            raise HTTPException(status_code=401, detail="Invalid OpenWA signature")

    try:
        delivery = json.loads(raw_body or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(delivery, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    data = delivery.get("data") if isinstance(delivery.get("data"), dict) else delivery
    if data.get("isGroup") or data.get("isStatusBroadcast") or any(
        s in str(data.get("chatId") or "") or s in str(data.get("from") or "")
        for s in ("@g.us", "@broadcast", "@newsletter")
    ):
        return {"status": "ok", "events_queued": 0, "ignored_groups": 1}

    session_id = str(delivery.get("sessionId") or data.get("sessionId") or "").strip()
    ws_row: dict | None = None
    if pool.is_open:
        try:
            async with pool.connection() as conn:
                ws_row = await resolve_workspace_for_webhook(
                    conn,
                    session_id=session_id,
                    business_phone=str(data.get("businessPhone") or delivery.get("businessPhone") or ""),
                )
        except Exception:
            ws_row = None

    ws_ctx = bind_workspace(ws_row["email"], ws_row) if ws_row and ws_row.get("email") else nullcontext()
    with ws_ctx:
        delivery, resolved_name = await _enrich_openwa_delivery(delivery)
        normalized = _normalize_openwa_delivery(delivery)
        if not normalized:
            return {"status": "ok", "events_queued": 0, "ignored_groups": 0}

        if ws_row and ws_row.get("email"):
            normalized["workspace_email"] = ws_row["email"]
        if session_id:
            normalized["openwa_session_id"] = session_id

        if resolved_name and isinstance(normalized.get("whatsappSmbMessageEcho"), dict):
            normalized["whatsappSmbMessageEcho"]["customerProfile"] = {"name": resolved_name}
        if normalized.get("source_provider") == "openwa":
            # Preserve raw JID/lid hint so worker can also re-home any legacy lid contacts
            raw_d = delivery.get("data") if isinstance(delivery.get("data"), dict) else delivery
            normalized["openwa_chat_id"] = str(raw_d.get("chatId") or raw_d.get("from") or raw_d.get("to") or "")

        if _single_user_lock_active() and not is_target_lead(normalized):
            return {"status": "ok", "events_queued": 0, "ignored_groups": 0}

        analysis_ms: float | None = None
        if pool.is_open and normalized["type"] in ("whatsapp.inbound_message.received", "whatsapp.smb.message.echoes"):
            try:
                is_echo = normalized["type"] == "whatsapp.smb.message.echoes"
                msg_obj = normalized.get("whatsappSmbMessageEcho" if is_echo else "whatsappInboundMessage") or {}
                msg_phone = str(msg_obj.get("to" if is_echo else "from") or "").strip()
                msg_text = str((msg_obj.get("text") or {}).get("body") or "")
                if not msg_text and isinstance(msg_obj.get(str(msg_obj.get("type") or "")), dict):
                    msg_text = str(msg_obj[str(msg_obj["type"])].get("caption") or "")
                msg_name = str((msg_obj.get("customerProfile") or {}).get("name") or "").strip() or None
                if msg_phone:
                    async with pool.connection() as conn:
                        analysis_ms = await fast_inline_ingest_message(
                            conn,
                            phone=msg_phone,
                            name=msg_name,
                            body=msg_text,
                            raw_type=str(msg_obj.get("type") or "text"),
                            direction="outbound" if is_echo else "inbound",
                            source="echo" if is_echo else "live",
                            wamid=str(msg_obj.get("id") or normalized["id"]),
                            sent_at=msg_obj.get("timestamp"),
                        )
                        await conn.commit()
            except Exception as exc:
                logger.debug("Fast inline analysis skipped cleanly (%s)", type(exc).__name__)

    await _enqueue_event(normalized["id"], normalized["type"], json.dumps(normalized))
    out: dict[str, object] = {"status": "ok", "events_queued": 1, "ignored_groups": 0}
    if analysis_ms is not None:
        out["analysis_ms"] = analysis_ms
    return out
