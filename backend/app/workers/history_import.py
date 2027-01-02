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


def _phone_digits(raw: str | None) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())


def _canonical_phone(raw: str | None) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if txt.lower().endswith("@lid"):
        # Never mangle an unresolved WhatsApp @lid privacy ID into a fake +phone number.
        return txt
    if "@" in txt:
        txt = txt.split("@", 1)[0].strip()
    digits = _phone_digits(txt)
    if len(digits) >= 7:
        return f"+{digits}"
    return txt


async def _upsert_contact(
    conn: Any,
    phone: str,
    name: str | None = None,
    workspace_email: str | None = None,
) -> str:
    from app.services.openwa_sync import choose_best_customer_name, is_phone_like_name
    from app.services.workspaces import current_workspace_email

    ws = (workspace_email or current_workspace_email()).strip().lower()
    canon = _canonical_phone(phone)
    clean_name = choose_best_customer_name(name, phone=canon)
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO contacts (workspace_email, phone, name)
            VALUES (%s, %s, %s)
            ON CONFLICT (workspace_email, phone) DO UPDATE SET
                name = COALESCE(NULLIF(EXCLUDED.name, ''), contacts.name),
                updated_at = NOW()
            RETURNING id, name
            """,
            (ws, canon, clean_name),
        )
        row = await cur.fetchone()
        contact_id = str(row["id"])
        existing_name = row.get("name")
        if clean_name and is_phone_like_name(existing_name, canon):
            await cur.execute(
                "UPDATE contacts SET name = %s, updated_at = NOW() WHERE id = %s",
                (clean_name, contact_id),
            )
    return contact_id


async def handle_history_event(
    conn: Any,
    raw_event: dict[str, Any],
    business_number: str = "",
) -> list[str]:
    """Import one-to-one messages from `whatsapp.smb.history` without triggering replies.

    Supports both YCloud single-message history events (`whatsappInboundMessage` /
    `whatsappMessage`) and Meta batched thread payloads (`whatsappSmbHistory.threads`).
    Returns unique contact IDs that received new historical messages.
    """
    touched: list[str] = []
    seen_cids: set[str] = set()
    biz_digits = _phone_digits(raw_event.get("businessNumber") or business_number)

    # Path 1: YCloud flat per-message history event (from single-user-pipeline.patch)
    single_items: list[tuple[str, str, dict[str, Any]]] = []
    if isinstance(raw_event.get("whatsappInboundMessage"), dict):
        m = raw_event["whatsappInboundMessage"]
        single_items.append(("inbound", str(m.get("from") or ""), m))
    elif isinstance(raw_event.get("whatsappMessage"), dict):
        m = raw_event["whatsappMessage"]
        single_items.append(("outbound", str(m.get("to") or ""), m))

    async with conn.cursor() as cur:
        for direction, customer_phone, msg in single_items:
            wamid = msg.get("wamid") or msg.get("id")
            if not customer_phone or "@g.us" in customer_phone or not wamid:
                continue
            body, msg_type = _extract_body(msg)
            sent_at = _parse_ts(msg.get("sendTime") or msg.get("createTime") or msg.get("timestamp"))
            name = (msg.get("customerProfile") or {}).get("name") if direction == "inbound" else None
            contact_id = await _upsert_contact(conn, customer_phone, name)
            await cur.execute(
                """
                INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                VALUES (%s, %s, %s, 'history', %s, %s, %s)
                ON CONFLICT (wamid) DO NOTHING
                RETURNING id
                """,
                (wamid, contact_id, direction, body, msg_type, sent_at),
            )
            if await cur.fetchone():
                if contact_id not in seen_cids:
                    seen_cids.add(contact_id)
                    touched.append(contact_id)

        if single_items:
            return touched

        # Path 2: Batched `whatsappSmbHistory.threads` / Meta thread chunks
        history = (
            raw_event.get("whatsappSmbHistory")
            or raw_event.get("history")
            or raw_event.get("data")
            or {}
        )
        threads = history.get("threads") or []
        flat_messages = history.get("messages") or []
        if not threads and flat_messages:
            threads = [{"messages": flat_messages}]

        imported = 0
        for thread in threads:
            thread_customer = str(thread.get("id") or thread.get("wa_id") or "")
            for msg in thread.get("messages") or []:
                from_num = str(msg.get("from") or "")
                to_num = str(msg.get("to") or "")
                if not from_num and not to_num and not thread_customer:
                    continue
                hc = msg.get("history_context") or {}
                from_digits = _phone_digits(from_num)
                is_outbound = (
                    msg.get("from_me") is True
                    or hc.get("from_me") is True
                    or str(msg.get("direction") or "").lower() == "outbound"
                    or bool(biz_digits and from_digits == biz_digits)
                )
                customer_phone = (to_num or thread_customer) if is_outbound else (from_num or thread_customer)
                if not customer_phone or "@g.us" in customer_phone:
                    continue
                if biz_digits and _phone_digits(customer_phone) == biz_digits:
                    continue

                direction = "outbound" if is_outbound else "inbound"
                wamid = msg.get("wamid") or msg.get("id")
                body, msg_type = _extract_body(msg)
                sent_at = _parse_ts(msg.get("timestamp") or msg.get("sendTime") or msg.get("createTime"))
                name = (msg.get("customerProfile") or {}).get("name") if direction == "inbound" else None
                contact_id = await _upsert_contact(conn, customer_phone, name)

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
                    if contact_id not in seen_cids:
                        seen_cids.add(contact_id)
                        touched.append(contact_id)

    logger.info("Imported %d historical WhatsApp messages (%d contacts touched, no replies triggered).", imported, len(touched))
    return touched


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
        contact_obj = item.get("contact") if isinstance(item.get("contact"), dict) else item
        phone = contact_obj.get("phoneNumber") or contact_obj.get("phone_number") or contact_obj.get("phone") or contact_obj.get("waId") or contact_obj.get("wa_id")
        if not phone:
            continue
        name = (
            contact_obj.get("fullName")
            or contact_obj.get("full_name")
            or contact_obj.get("firstName")
            or contact_obj.get("first_name")
            or contact_obj.get("name")
        )
        await _upsert_contact(conn, str(phone), str(name) if name else None)
        synced += 1
    logger.info("Synced %d contacts from app.state.sync.", synced)
    return synced
