"""History & app state sync worker handlers.

CRITICAL RULE: Historical chats imported via `whatsapp.smb.history` or contact syncs
via `whatsapp.smb.app.state.sync` MUST NEVER trigger an AI reply or overwrite existing messages.
"""

import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


def _parse_ts(raw_ts: Any) -> datetime:
    if raw_ts is None:
        return datetime.now(timezone.utc)
    if isinstance(raw_ts, (int, float)):
        return datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
    if isinstance(raw_ts, str):
        try:
            if raw_ts.isdigit():
                return datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
            return datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _extract_body(msg: dict[str, Any]) -> tuple[str, str]:
    msg_type = str(msg.get("type", "text"))
    if msg_type == "text":
        text_obj = msg.get("text")
        if isinstance(text_obj, dict):
            return str(text_obj.get("body", "")), msg_type
        return str(text_obj or ""), msg_type
    if msg_type == "image":
        cap = (msg.get("image") or {}).get("caption", "")
        return f"[Image] {cap}".strip(), msg_type
    if msg_type == "document":
        cap = (msg.get("document") or {}).get("caption", "")
        return f"[Document] {cap}".strip(), msg_type
    if msg_type == "audio":
        return "[Voice/Audio note]", msg_type
    if msg_type == "video":
        cap = (msg.get("video") or {}).get("caption", "")
        return f"[Video] {cap}".strip(), msg_type
    return f"[{msg_type}]", msg_type


async def _upsert_contact(conn: Any, phone: str, name: str | None = None) -> str:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO contacts (phone, name)
            VALUES (%s, %s)
            ON CONFLICT (phone) DO UPDATE SET
                name = COALESCE(NULLIF(EXCLUDED.name, ''), contacts.name),
                updated_at = NOW()
            RETURNING id
            """,
            (phone, name),
        )
        row = await cur.fetchone()
    return str(row["id"])


async def handle_history_event(conn: Any, raw_event: dict[str, Any], business_number: str) -> int:
    """Import one-to-one messages from `whatsapp.smb.history` without triggering replies."""
    history = (
        raw_event.get("whatsappSmbHistory")
        or raw_event.get("history")
        or raw_event.get("data")
        or {}
    )
    threads = history.get("threads") or []
    # Also support flat messages list if YCloud delivers a flat payload variant
    flat_messages = history.get("messages") or []
    if not threads and flat_messages:
        threads = [{"messages": flat_messages}]

    imported = 0
    async with conn.cursor() as cur:
        for thread in threads:
            for msg in thread.get("messages") or []:
                from_num = str(msg.get("from") or "")
                to_num = str(msg.get("to") or "")
                if not from_num and not to_num:
                    continue
                is_outbound = bool(business_number and from_num == business_number)
                customer_phone = to_num if is_outbound else from_num
                if not customer_phone or "@g.us" in customer_phone:
                    # Skip group chats per coexistence history limits
                    continue
                direction = "outbound" if is_outbound else "inbound"
                wamid = msg.get("wamid") or msg.get("id")
                body, msg_type = _extract_body(msg)
                sent_at = _parse_ts(msg.get("timestamp") or msg.get("createTime"))
                contact_id = await _upsert_contact(conn, customer_phone)

                await cur.execute(
                    """
                    INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                    VALUES (%s, %s, %s, 'history', %s, %s, %s)
                    ON CONFLICT (wamid) DO NOTHING
                    """,
                    (wamid, contact_id, direction, body, msg_type, sent_at),
                )
                if cur.rowcount:
                    imported += 1

    logger.info("Imported %d historical WhatsApp messages (no replies triggered).", imported)
    return imported


async def handle_app_state_sync(conn: Any, raw_event: dict[str, Any]) -> int:
    """Sync contact names/state from `whatsapp.smb.app.state.sync`."""
    payload = (
        raw_event.get("whatsappSmbAppStateSync")
        or raw_event.get("appStateSync")
        or raw_event.get("data")
        or {}
    )
    items = payload.get("stateSync") or payload.get("contacts") or []
    synced = 0
    for item in items:
        phone = item.get("phoneNumber") or item.get("phone") or item.get("waId")
        if not phone:
            continue
        name = item.get("fullName") or item.get("firstName") or item.get("name")
        await _upsert_contact(conn, str(phone), str(name) if name else None)
        synced += 1
    logger.info("Synced %d contacts from app.state.sync.", synced)
    return synced
