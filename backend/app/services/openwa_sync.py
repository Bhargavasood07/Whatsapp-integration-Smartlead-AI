"""OpenWA identity resolution (@lid -> E.164 phone & customer name) and catch-up sync."""

from __future__ import annotations

import logging
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import settings
from app.services.openwa import OpenWAClient, OpenWAError, extract_phone_from_openwa
from app.services.workspaces import current_workspace_email, workspace_setting
from app.workers.history_import import _parse_ts

logger = logging.getLogger(__name__)

_IDENTITY_TTL_SECONDS = 300.0
_NEGATIVE_TTL_SECONDS = 30.0
_SESSION_TTL_SECONDS = 300.0
_NON_INDIVIDUAL_SUFFIXES = ("@g.us", "@broadcast", "@newsletter")
_ALLOWED_CHAT_KINDS = {"", "contact", "private", "chat", "lid", "individual"}
_SKIP_HISTORY_TYPES = {"revoked", "masked", "protocol", "e2e_notification", "gp2"}
_PLACEHOLDER_NAMES = {"", "-", "unknown", "customer", "whatsapp customer", "whatsapp user", "user"}

# Caches keyed by session_id / (session_id, jid)
_SESSION_META_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_IDENTITY_CACHE: dict[tuple[str, str], tuple[float, dict[str, str | None]]] = {}
_LAST_CHAT_STATE: dict[tuple[str, str], tuple[int, int]] = {}
_WEBHOOK_ENSURED: set[str] = set()


def clear_openwa_identity_caches() -> None:
    """Reset in-memory resolution caches (helpful in unit tests)."""
    _SESSION_META_CACHE.clear()
    _IDENTITY_CACHE.clear()
    _LAST_CHAT_STATE.clear()
    _WEBHOOK_ENSURED.clear()


def is_lid_jid(value: str | None) -> bool:
    return str(value or "").strip().lower().endswith("@lid")


def _digits(value: str | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def is_phone_like_name(name: str | None, phone: str | None = None) -> bool:
    """True when `name` is empty, a placeholder, a WhatsApp JID, or just a formatted phone number."""
    txt = str(name or "").strip()
    if not txt:
        return True
    low = txt.casefold()
    if low in _PLACEHOLDER_NAMES or low.endswith("@lid") or low.endswith("@c.us") or low.endswith("@g.us"):
        return True
    stripped = re.sub(r"[+\s\-().]+", "", txt)
    if stripped.isdigit() and len(stripped) >= 7:
        return True
    if phone:
        p_digits = _digits(phone)
        if p_digits and stripped == p_digits:
            return True
    return False


def is_owner_name(name: str | None, owner_names: tuple[str, ...] = ()) -> bool:
    txt = str(name or "").strip().casefold()
    if not txt:
        return False
    return any(txt == str(o or "").strip().casefold() for o in owner_names if str(o or "").strip())


def choose_best_customer_name(
    *candidates: str | None,
    phone: str | None = None,
    owner_names: tuple[str, ...] = (),
) -> str | None:
    """Pick the highest-priority human customer display name, ignoring phone strings & owner names."""
    for cand in candidates:
        txt = " ".join(str(cand or "").split()).strip()
        if not txt:
            continue
        if is_owner_name(txt, owner_names=owner_names):
            continue
        if is_phone_like_name(txt, phone=phone):
            continue
        return txt
    return None


def extract_openwa_history_body(msg: dict[str, Any]) -> tuple[str, str]:
    """Normalize body & raw_type from OpenWA REST history or webhook payloads."""
    raw_type = str(msg.get("type") or "text").lower()
    norm_type = "audio" if raw_type in ("voice", "ptt") else raw_type
    body = str(msg.get("body") or "").strip()
    if not body and isinstance(msg.get("text"), dict):
        body = str(msg["text"].get("body") or "").strip()
    if norm_type == "text":
        return body, "text"
    if norm_type == "image":
        return (f"[Image] {body}" if body else "[Image]").strip(), "image"
    if norm_type == "document":
        return (f"[Document] {body}" if body else "[Document]").strip(), "document"
    if norm_type == "audio":
        return "[Voice/Audio note]", "audio"
    if norm_type == "video":
        return (f"[Video] {body}" if body else "[Video]").strip(), "video"
    if norm_type == "location":
        loc = msg.get("location") if isinstance(msg.get("location"), dict) else {}
        label = str(loc.get("name") or loc.get("address") or body or "").strip()
        return (f"[Location] {label}" if label else "[Location]").strip(), "location"
    if norm_type == "sticker":
        return "[Sticker]", "sticker"
    if norm_type in ("contact", "vcard", "multi_vcard"):
        return (f"[Contact] {body}" if body else "[Contact card]").strip(), "contact"
    if norm_type == "call":
        return "[WhatsApp Call]", "call"
    return (body or f"[{raw_type}]"), norm_type


async def _get_session_meta(client: OpenWAClient, session_id: str) -> dict[str, str]:
    now = time.monotonic()
    cached = _SESSION_META_CACHE.get(session_id)
    if cached and cached[0] > now:
        return cached[1]
    meta = {"phone": "", "push_name": ""}
    try:
        sess = await client.get_session(session_id)
        if isinstance(sess, dict):
            raw_ph = str(sess.get("phone") or "").strip()
            meta["phone"] = extract_phone_from_openwa(raw_ph) if raw_ph else ""
            meta["push_name"] = str(sess.get("pushName") or "").strip()
    except (httpx.HTTPError, OpenWAError, RuntimeError):
        pass
    ttl = _IDENTITY_TTL_SECONDS if meta["phone"] else _NEGATIVE_TTL_SECONDS
    _SESSION_META_CACHE[session_id] = (now + ttl, meta)
    return meta


async def resolve_openwa_identity(
    raw_jid: str | None,
    *,
    session_id: str | None = None,
    phone_hint: str | None = None,
    name_hint: str | None = None,
    chat_name_hint: str | None = None,
    is_outbound: bool = False,
    client: OpenWAClient | None = None,
) -> dict[str, str | None]:
    """Resolve an OpenWA JID (`@lid` or `@c.us`) to its real `+<phone>` and customer display name."""
    jid = str(raw_jid or "").strip()
    initial_phone = extract_phone_from_openwa(jid, phone_hint)
    effective_name_hint = None if is_outbound else name_hint
    initial_name = choose_best_customer_name(effective_name_hint, chat_name_hint, phone=initial_phone)

    if not jid or not settings.openwa_api_key.strip():
        return {"phone": initial_phone, "name": initial_name, "chat_id": jid, "owner_push_name": None}

    owa = client or OpenWAClient()
    sid = (session_id or owa.session_id or settings.openwa_session_id or "").strip()
    if not sid:
        try:
            sid = await owa.resolve_session_id()
        except (httpx.HTTPError, OpenWAError, RuntimeError):
            return {"phone": initial_phone, "name": initial_name, "chat_id": jid, "owner_push_name": None}

    smeta = await _get_session_meta(owa, sid)
    owner_names = tuple(o for o in (smeta.get("push_name"),) if o)
    initial_name = choose_best_customer_name(
        effective_name_hint, chat_name_hint, phone=initial_phone, owner_names=owner_names
    )

    needs_lookup = is_lid_jid(initial_phone) or not initial_phone.startswith("+") or initial_name is None or is_outbound
    if not needs_lookup:
        return {
            "phone": initial_phone,
            "name": initial_name,
            "chat_id": jid,
            "owner_push_name": smeta.get("push_name") or None,
        }

    now = time.monotonic()
    cache_key = (sid, jid)
    cached = _IDENTITY_CACHE.get(cache_key)
    if cached and cached[0] > now:
        cval = dict(cached[1])
        merged_name = choose_best_customer_name(
            cval.get("name"), effective_name_hint, chat_name_hint, phone=cval.get("phone") or initial_phone, owner_names=owner_names
        )
        cval["name"] = merged_name
        return cval

    resolved_phone = initial_phone
    contact_data: dict[str, Any] = {}
    encoded_jid = urllib.parse.quote(jid, safe="")

    try:
        resp = await owa._request_with_retry("GET", f"/sessions/{sid}/contacts/{encoded_jid}")
        if isinstance(resp, dict):
            contact_data = resp
    except (httpx.HTTPError, OpenWAError, RuntimeError) as exc:
        logger.debug("OpenWA contact lookup skipped for %s: %s", jid, type(exc).__name__)

    cand_number = str(contact_data.get("number") or "").strip()
    cand_id = str(contact_data.get("id") or "").strip()
    if cand_number and _digits(cand_number) and not is_lid_jid(cand_id):
        resolved_phone = extract_phone_from_openwa(cand_id or cand_number, cand_number)
    elif cand_id and not is_lid_jid(cand_id):
        resolved_phone = extract_phone_from_openwa(cand_id, cand_number)

    if is_lid_jid(resolved_phone) or not resolved_phone.startswith("+"):
        try:
            ph_resp = await owa._request_with_retry("GET", f"/sessions/{sid}/contacts/{encoded_jid}/phone")
            if isinstance(ph_resp, dict):
                ph_val = str(ph_resp.get("phone") or "").strip()
                if ph_val and len(_digits(ph_val)) >= 7:
                    resolved_phone = f"+{_digits(ph_val)}"
        except (httpx.HTTPError, OpenWAError, RuntimeError) as exc:
            logger.debug("OpenWA LID->phone lookup skipped for %s: %s", jid, type(exc).__name__)

    best_name = choose_best_customer_name(
        contact_data.get("name"),
        contact_data.get("shortName"),
        contact_data.get("pushName"),
        contact_data.get("verifiedName"),
        effective_name_hint,
        chat_name_hint,
        phone=resolved_phone,
        owner_names=owner_names,
    )

    result: dict[str, str | None] = {
        "phone": resolved_phone or initial_phone,
        "name": best_name,
        "chat_id": jid,
        "owner_push_name": smeta.get("push_name") or None,
    }
    ttl = _IDENTITY_TTL_SECONDS if str(result["phone"] or "").startswith("+") else _NEGATIVE_TTL_SECONDS
    _IDENTITY_CACHE[cache_key] = (now + ttl, result)
    return dict(result)


async def _merge_contact_ids(conn: Any, legacy_id: str, target_id: str, best_name: str | None = None) -> None:
    if legacy_id == target_id:
        return
    async with conn.cursor() as cur:
        for table in ("messages", "drafts", "text_analyses", "auto_reply_log"):
            await cur.execute(f"UPDATE {table} SET contact_id = %s WHERE contact_id = %s", (target_id, legacy_id))

        await cur.execute(
            "SELECT * FROM leads WHERE contact_id = %s ORDER BY COALESCE(order_number, 1) ASC",
            (target_id,),
        )
        target_leads = await cur.fetchall()
        await cur.execute(
            "SELECT * FROM leads WHERE contact_id = %s ORDER BY COALESCE(order_number, 1) ASC",
            (legacy_id,),
        )
        legacy_leads = await cur.fetchall()
        if legacy_leads and not target_leads:
            await cur.execute("UPDATE leads SET contact_id = %s WHERE contact_id = %s", (target_id, legacy_id))
        elif legacy_leads and target_leads:
            max_order = max(int(r.get("order_number") or 1) for r in target_leads)
            primary_target = target_leads[-1]
            for lrow in legacy_leads:
                # Merge identical single-order stubs cleanly, otherwise preserve distinct orders sequentially
                if len(legacy_leads) == 1 and not (lrow.get("quantity") or lrow.get("rate") or lrow.get("quality")):
                    await cur.execute(
                        """
                        UPDATE leads
                        SET message_count = COALESCE(message_count, 0) + %s,
                            inbound_count = COALESCE(inbound_count, 0) + %s,
                            outbound_count = COALESCE(outbound_count, 0) + %s,
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (
                            int(lrow.get("message_count") or 0),
                            int(lrow.get("inbound_count") or 0),
                            int(lrow.get("outbound_count") or 0),
                            str(primary_target["id"]),
                        ),
                    )
                    await cur.execute("DELETE FROM leads WHERE id = %s", (str(lrow["id"]),))
                else:
                    max_order += 1
                    await cur.execute(
                        "UPDATE leads SET contact_id = %s, order_number = %s, updated_at = NOW() WHERE id = %s",
                        (target_id, max_order, str(lrow["id"])),
                    )

        await cur.execute("SELECT id FROM customer_memory WHERE contact_id = %s", (target_id,))
        target_mem = await cur.fetchone()
        if target_mem:
            await cur.execute("DELETE FROM customer_memory WHERE contact_id = %s", (legacy_id,))
        else:
            await cur.execute("UPDATE customer_memory SET contact_id = %s WHERE contact_id = %s", (target_id, legacy_id))

        if best_name:
            await cur.execute(
                "SELECT name, phone FROM contacts WHERE id = %s",
                (target_id,),
            )
            trow = await cur.fetchone()
            if trow and is_phone_like_name(trow.get("name"), trow.get("phone")):
                await cur.execute(
                    "UPDATE contacts SET name = %s, updated_at = NOW() WHERE id = %s",
                    (best_name, target_id),
                )
        await cur.execute("DELETE FROM contacts WHERE id = %s", (legacy_id,))


async def rehome_lid_contact_in_db(
    conn: Any,
    lid_jid: str,
    real_phone: str,
    *,
    best_name: str | None = None,
) -> bool:
    """Migrate/merge any legacy `@lid` or fake `+<lid>` contact row to its resolved real phone."""
    lid_digits = _digits(lid_jid)
    real_digits = _digits(real_phone)
    if not lid_digits or not real_digits or lid_digits == real_digits or not real_phone.startswith("+"):
        return False

    ws_email = current_workspace_email()
    legacy_candidates = tuple(
        dict.fromkeys([lid_jid.strip(), f"{lid_digits}@lid", f"+{lid_digits}", lid_digits])
    )
    async with conn.cursor() as cur:
        placeholders = ", ".join(["%s"] * len(legacy_candidates))
        await cur.execute(
            f"SELECT id, phone, name FROM contacts WHERE workspace_email = %s AND phone IN ({placeholders})",
            (ws_email, *legacy_candidates),
        )
        legacy_rows = await cur.fetchall()
        if not legacy_rows:
            return False

        await cur.execute(
            "SELECT id, phone, name FROM contacts WHERE workspace_email = %s AND phone = %s",
            (ws_email, real_phone),
        )
        target_row = await cur.fetchone()

    changed = False
    target_id = str(target_row["id"]) if target_row else None
    for lrow in legacy_rows:
        lid_id = str(lrow["id"])
        if target_id is None:
            new_name = best_name if (best_name and is_phone_like_name(lrow.get("name"), real_phone)) else (
                lrow.get("name") if not is_phone_like_name(lrow.get("name"), real_phone) else best_name
            )
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE contacts SET phone = %s, name = %s, updated_at = NOW() WHERE id = %s",
                    (real_phone, new_name, lid_id),
                )
            target_id = lid_id
            changed = True
        else:
            await _merge_contact_ids(conn, lid_id, target_id, best_name=best_name)
            changed = True
    return changed


async def repair_existing_lid_contacts(
    conn: Any,
    *,
    client: OpenWAClient | None = None,
    session_id: str | None = None,
) -> int:
    """Repair existing DB contacts that still hold fake `+<lid>` phone numbers or placeholder names."""
    api_key = str((client.api_key if client else "") or workspace_setting("openwa_api_key", "") or settings.openwa_api_key).strip()
    if not api_key:
        return 0

    owa = client or OpenWAClient()
    sid = (session_id or owa.session_id or str(workspace_setting("openwa_session_id", "") or settings.openwa_session_id) or "").strip()
    if not sid:
        try:
            sid = await owa.resolve_session_id()
        except (httpx.HTTPError, OpenWAError, RuntimeError):
            return 0

    smeta = await _get_session_meta(owa, sid)
    owner_names = tuple(o for o in (smeta.get("push_name"),) if o)
    ws_email = current_workspace_email()

    async with conn.cursor() as cur:
        await cur.execute("SELECT id, phone, name FROM contacts WHERE workspace_email = %s", (ws_email,))
        contacts = await cur.fetchall()
        await cur.execute(
            "SELECT contact_id, wamid FROM messages WHERE wamid LIKE '%@lid%' AND contact_id IN (SELECT id FROM contacts WHERE workspace_email = %s)",
            (ws_email,),
        )
        lid_msgs = await cur.fetchall()

    cid_to_lid: dict[str, str] = {}
    for row in lid_msgs:
        wamid = str(row.get("wamid") or "")
        match = re.search(r"(\d{7,}@lid)", wamid)
        if match:
            cid_to_lid[str(row["contact_id"])] = match.group(1)

    repaired = 0
    for row in contacts:
        cid = str(row["id"])
        phone = str(row.get("phone") or "").strip()
        cur_name = row.get("name")
        lid_jid = cid_to_lid.get(cid)
        digits = _digits(phone)
        if not lid_jid and (is_lid_jid(phone) or (len(digits) >= 13 and not phone.startswith("+91"))):
            lid_jid = phone if is_lid_jid(phone) else f"{digits}@lid"

        lookup_jid = lid_jid or (f"{digits}@c.us" if digits else "")
        if not lookup_jid:
            continue

        needs_phone_fix = bool(lid_jid and (is_lid_jid(phone) or digits == _digits(lid_jid)))
        needs_name_fix = is_phone_like_name(cur_name, phone) or is_owner_name(cur_name, owner_names=owner_names)
        if not needs_phone_fix and not needs_name_fix:
            continue

        ident = await resolve_openwa_identity(
            lookup_jid,
            session_id=sid,
            client=owa,
        )
        real_phone = str(ident.get("phone") or "").strip()
        best_name = ident.get("name")

        if lid_jid and real_phone.startswith("+") and _digits(real_phone) != _digits(lid_jid):
            if await rehome_lid_contact_in_db(conn, lid_jid, real_phone, best_name=best_name):
                repaired += 1
        elif needs_name_fix:
            cleaned_cur = None if (is_phone_like_name(cur_name, phone) or is_owner_name(cur_name, owner_names=owner_names)) else cur_name
            new_name = best_name or cleaned_cur
            if new_name != cur_name:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE contacts SET name = %s, updated_at = NOW() WHERE id = %s",
                        (new_name, cid),
                    )
                repaired += 1

    return repaired


async def ensure_direct_smartlead_webhook(client: OpenWAClient, session_id: str) -> None:
    """Register direct OpenWA -> SmartLead fallback webhook alongside n8n (deduped via event ID)."""
    if not session_id or session_id in _WEBHOOK_ENSURED:
        return
    try:
        base_url = "http://host.docker.internal:8000/webhooks/openwa"
        url = (
            f"{base_url}?secret={urllib.parse.quote(settings.openwa_webhook_secret)}"
            if settings.openwa_webhook_secret.strip()
            else base_url
        )
        existing = await client.list_webhooks(session_id)
        for wh in existing:
            wh_url = str(wh.get("url") or "")
            if "/webhooks/openwa" in wh_url and wh.get("active", True):
                _WEBHOOK_ENSURED.add(session_id)
                return
        await client.register_webhook_endpoint(
            session_id,
            webhook_url=url,
            secret=settings.openwa_webhook_secret.strip() or None,
            events=["message.received", "message.sent", "session.status"],
        )
        _WEBHOOK_ENSURED.add(session_id)
        logger.info("Registered direct OpenWA -> SmartLead fallback webhook for session %s", session_id)
    except Exception as exc:
        logger.debug("Direct OpenWA fallback webhook check skipped: %s", type(exc).__name__)


async def sync_openwa_recent_messages(
    conn: Any,
    *,
    chat_limit: int = 25,
    messages_per_chat: int = 25,
    chat_phone: str = "",
    analyze: bool = True,
    max_age_days: int | None = None,
    only_changed: bool = False,
    redrive_failures: bool = True,
    live_recent_cutoff_hours: int | None = None,
    client: OpenWAClient | None = None,
) -> dict[str, Any]:
    """Catch up missed 1-on-1 WhatsApp messages & resolve real `@lid` phones/names from OpenWA."""
    from app.workers.history_import import _upsert_contact
    from app.workers.message_worker import _process_analyze_marketing

    api_key = str((client.api_key if client else "") or workspace_setting("openwa_api_key", "") or settings.openwa_api_key).strip()
    if not api_key:
        return {
            "status": "skipped",
            "reason": "OPENWA_API_KEY not configured",
            "chats_scanned": 0,
            "messages_fetched": 0,
            "messages_inserted": 0,
            "contacts_updated": 0,
            "contacts_repaired": 0,
        }

    owa = client or OpenWAClient()
    try:
        sid = await owa.resolve_session_id()
    except OpenWAError as exc:
        return {
            "status": "error",
            "reason": str(exc),
            "chats_scanned": 0,
            "messages_fetched": 0,
            "messages_inserted": 0,
            "contacts_updated": 0,
            "contacts_repaired": 0,
        }

    smeta = await _get_session_meta(owa, sid)
    biz_digits = _digits(smeta.get("phone") or workspace_setting("wa_business_number", ""))
    owner_names = tuple(o for o in (smeta.get("push_name"),) if o)

    if redrive_failures:
        try:
            await owa._request_with_retry("POST", "/webhooks/delivery-failures/redrive")
        except (httpx.HTTPError, OpenWAError, RuntimeError):
            pass

    repaired = await repair_existing_lid_contacts(conn, client=owa, session_id=sid)

    targets: list[tuple[str, str | None, str | None, int, int]] = []
    if chat_phone.strip():
        raw_target = chat_phone.strip()
        if is_lid_jid(raw_target):
            targets.append((raw_target, None, None, 0, 0))
        else:
            from app.services.openwa import normalize_openwa_chat_id
            targets.append((normalize_openwa_chat_id(raw_target), None, raw_target, 0, 0))
    else:
        chats = await owa.list_chats(sid, limit=max(100, min(500, chat_limit * 4)))
        filtered_chats: list[dict[str, Any]] = []
        min_ts = 0
        if max_age_days is not None and max_age_days > 0:
            min_ts = int((datetime.now(timezone.utc) - timedelta(days=max_age_days)).timestamp())

        for ch in chats:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("id") or "").strip()
            if not cid or ch.get("isGroup") or any(s in cid for s in _NON_INDIVIDUAL_SUFFIXES):
                continue
            kind = str(ch.get("kind") or "").lower()
            if kind and kind not in _ALLOWED_CHAT_KINDS:
                continue
            ts = int(ch.get("timestamp") or 0)
            if min_ts and ts and ts < min_ts:
                continue
            filtered_chats.append(ch)

        filtered_chats.sort(key=lambda c: int(c.get("timestamp") or 0), reverse=True)
        for ch in filtered_chats:
            cid = str(ch.get("id") or "").strip()
            ts = int(ch.get("timestamp") or 0)
            unread = int(ch.get("unreadCount") or 0)
            if only_changed and _LAST_CHAT_STATE.get((sid, cid)) == (ts, unread):
                continue
            targets.append(
                (
                    cid,
                    str(ch.get("name") or "").strip() or None,
                    str(ch.get("phone") or "").strip() or None,
                    ts,
                    unread,
                )
            )
            if len(targets) >= chat_limit:
                break

    chats_scanned = 0
    messages_fetched = 0
    messages_inserted = 0
    touched_cids: list[str] = []
    seen_cids: set[str] = set()
    recent_cutoff = (
        datetime.now(timezone.utc) - timedelta(hours=live_recent_cutoff_hours)
        if live_recent_cutoff_hours is not None and live_recent_cutoff_hours > 0
        else None
    )

    for chat_id, chat_name, chat_phone_hint, chat_ts, chat_unread in targets:
        ident = await resolve_openwa_identity(
            chat_id,
            session_id=sid,
            phone_hint=chat_phone_hint,
            chat_name_hint=chat_name,
            is_outbound=False,
            client=owa,
        )
        phone = str(ident.get("phone") or "").strip()
        if not phone:
            continue
        if biz_digits and _digits(phone) == biz_digits and not chat_phone.strip():
            # Skip owner's own "Message Yourself" thread before fetching history
            _LAST_CHAT_STATE[(sid, chat_id)] = (chat_ts, chat_unread)
            continue

        raw_msgs: list[dict[str, Any]] = []
        try:
            raw_msgs = await owa.get_chat_history(sid, chat_id, limit=messages_per_chat)
        except (httpx.HTTPError, OpenWAError):
            raw_msgs = []
        if not raw_msgs:
            try:
                raw_msgs = await owa.list_messages(sid, chat_id=chat_id, limit=messages_per_chat)
            except (httpx.HTTPError, OpenWAError):
                raw_msgs = []

        chats_scanned += 1
        if is_lid_jid(chat_id) and phone.startswith("+") and _digits(phone) != _digits(chat_id):
            await rehome_lid_contact_in_db(conn, chat_id, phone, best_name=ident.get("name"))

        contact_name = ident.get("name")
        contact_id = await _upsert_contact(conn, phone, contact_name)

        # Update cached chat state after successful fetch
        if not chat_phone.strip():
            _LAST_CHAT_STATE[(sid, chat_id)] = (chat_ts, chat_unread)

        for msg in raw_msgs:
            if not isinstance(msg, dict):
                continue
            messages_fetched += 1
            wamid = str(msg.get("waMessageId") or msg.get("id") or "").strip()
            if not wamid:
                continue
            raw_type = str(msg.get("type") or "text").lower()
            if raw_type in _SKIP_HISTORY_TYPES:
                continue

            direction_str = str(msg.get("direction") or "").lower()
            is_outbound = bool(msg.get("fromMe", False)) or direction_str == "outgoing"
            direction = "outbound" if is_outbound else "inbound"
            body, msg_type = extract_openwa_history_body(msg)
            if not body and msg_type in ("unknown", "revoked", "masked"):
                continue

            sent_at = _parse_ts(msg.get("timestamp"))
            if not is_outbound:
                contact_obj = msg.get("contact") if isinstance(msg.get("contact"), dict) else {}
                msg_name = choose_best_customer_name(
                    contact_obj.get("name"),
                    contact_obj.get("pushName"),
                    msg.get("pushName"),
                    msg.get("notifyName"),
                    msg.get("chatName"),
                    phone=phone,
                    owner_names=owner_names,
                )
                if msg_name and msg_name != contact_name:
                    contact_name = msg_name
                    contact_id = await _upsert_contact(conn, phone, contact_name)

            if recent_cutoff is not None and sent_at >= recent_cutoff:
                source_val = "echo" if is_outbound else "live"
            else:
                source_val = "history"

            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id FROM messages WHERE wamid IN (%s, %s)",
                    (wamid, f"openwa:{wamid}"),
                )
                if await cur.fetchone() is not None:
                    continue

                if not is_outbound:
                    await cur.execute(
                        """
                        UPDATE contacts
                        SET last_inbound_at = GREATEST(COALESCE(last_inbound_at, %s), %s),
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (sent_at, sent_at, contact_id),
                    )

                await cur.execute(
                    """
                    INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (wamid) DO NOTHING
                    RETURNING id
                    """,
                    (wamid, contact_id, direction, source_val, body, msg_type, sent_at),
                )
                inserted_row = await cur.fetchone()
                if inserted_row is not None:
                    messages_inserted += 1
                    await cur.execute(
                        """
                        INSERT INTO excel_message_sync (message_id, status)
                        VALUES (%s, 'pending')
                        ON CONFLICT (message_id) DO NOTHING
                        """,
                        (str(inserted_row["id"]),),
                    )
                    if contact_id not in seen_cids:
                        seen_cids.add(contact_id)
                        touched_cids.append(contact_id)

    if analyze and touched_cids:
        for cid in touched_cids:
            await _process_analyze_marketing(conn, {"contact_id": cid})

    await conn.commit()
    return {
        "status": "fetched",
        "session_id": sid,
        "chats_scanned": chats_scanned,
        "messages_fetched": messages_fetched,
        "messages_inserted": messages_inserted,
        "contacts_updated": len(touched_cids),
        "contacts_repaired": repaired,
    }
