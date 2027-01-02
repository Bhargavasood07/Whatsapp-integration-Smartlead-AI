"""Shared per-contact order differentiation & paused-chat data preservation service."""

from __future__ import annotations

import logging
import re
from typing import Any

from app.services.scoring import followup_plan_for
from app.services.takeover import is_chat_paused

logger = logging.getLogger(__name__)

GENERIC_SERVICES = frozenset(
    {
        "",
        "general whatsapp inquiry",
        "custom gifting & packaging",
        "google sheet entry",
    }
)

_EXPLICIT_NEW_ORDER_RE = re.compile(
    r"\b(?:"
    r"(?:another|new|second|third|fourth|next|separate|different|additional|one\s+more|extra|ek\s+aur|naya|nayi|dusra|doosra)\s+"
    r"(?:order|enquiry|inquiry|requirement|quote|batch|job|request)"
    r"|order\s*#?\s*[2-9]\d*"
    r")\b",
    re.IGNORECASE,
)

_REVISION_RE = re.compile(
    r"\b(?:instead\s+of|change\s+(?:it\s+)?to|make\s+it|revise\s+to|update\s+(?:it\s+)?to|correction)\b",
    re.IGNORECASE,
)

_ALSO_NEED_RE = re.compile(
    r"\b(?:also\s+(?:need|want|require|order)|plus\s+(?:need|want|\d+)|along\s+with\s+\d+)\b",
    re.IGNORECASE,
)


def _clean(val: Any) -> str:
    return str(val or "").strip()


def _norm_service(val: Any) -> str:
    return re.sub(r"\s+", " ", _clean(val)).lower()


def _is_generic_service(val: Any) -> bool:
    return _norm_service(val) in GENERIC_SERVICES


def _product_family(val: Any) -> str:
    low = _norm_service(val)
    if low in GENERIC_SERVICES:
        return ""
    if any(k in low for k in ("t-shirt", "tshirt", "apparel", "shirt", "uniform")):
        return "apparel"
    if any(k in low for k in ("mug", "bottle", "merchandise", "diary", "pen", "keychain")):
        return "merchandise"
    if "corporate" in low and ("hamper" in low or "gift" in low):
        return "corporate_hamper"
    if "wedding" in low and ("hamper" in low or "box" in low or "gift" in low):
        return "wedding_hamper"
    if "hamper" in low:
        return "hamper"
    if "box" in low or "packaging" in low:
        return "box_packaging"
    if "branding" in low or "printing" in low or "foil" in low:
        return "branding"
    if "support" in low or "replacement" in low or "refund" in low:
        return "support"
    return re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:48]


def _digits_only(val: Any) -> str:
    return "".join(ch for ch in str(val or "") if ch.isdigit())


def _slug(val: Any) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(val or "").lower()).strip("-")
    return s[:40] or "inquiry"


def build_order_label(order_number: int, service_needed: str | None = None, quantity: str | None = None) -> str:
    svc = _clean(service_needed)
    qty = _clean(quantity)
    parts = [f"Order #{max(1, int(order_number or 1))}"]
    if svc and not _is_generic_service(svc):
        parts.append(svc)
    elif qty:
        parts.append(qty)
    else:
        parts.append("Inquiry")
    return " · ".join(parts)


def build_order_key(order_number: int, service_needed: str | None = None) -> str:
    fam = _product_family(service_needed)
    return f"order-{max(1, int(order_number or 1))}-{fam}" if fam else f"order-{max(1, int(order_number or 1))}"


def _has_concrete_order_fields(fields: dict[str, Any]) -> bool:
    if not _is_generic_service(fields.get("service_needed") or fields.get("product_interest")):
        return True
    return any(
        _clean(fields.get(k))
        for k in ("order_quantity", "quantity", "rate", "quality", "order_size", "target_date", "time_due")
    )


def _orders_conflict_for_split(existing: dict[str, Any], incoming: dict[str, Any], message_text: str) -> tuple[bool, int]:
    """Return (is_conflict_needing_new_row, match_score_if_same_order)."""
    if not _has_concrete_order_fields(incoming):
        return False, 1

    old_svc = _clean(existing.get("service_needed") or existing.get("product_interest"))
    new_svc = _clean(incoming.get("service_needed") or incoming.get("product_interest"))
    old_fam = _product_family(old_svc)
    new_fam = _product_family(new_svc)

    old_qty_d = _digits_only(existing.get("quantity"))
    new_qty_d = _digits_only(incoming.get("order_quantity") or incoming.get("quantity"))
    old_qual = _clean(existing.get("quality")).lower()
    new_qual = _clean(incoming.get("quality")).lower()
    old_rate_d = _digits_only(existing.get("rate"))
    new_rate_d = _digits_only(incoming.get("rate"))
    old_due = _clean(existing.get("target_date")).lower()
    new_due = _clean(incoming.get("time_due") or incoming.get("target_date")).lower()

    is_explicit_new = bool(_EXPLICIT_NEW_ORDER_RE.search(message_text or ""))
    is_additive = bool(_ALSO_NEED_RE.search(message_text or ""))
    is_revision = bool(_REVISION_RE.search(message_text or ""))
    is_closed_stage = _clean(existing.get("stage")) in ("Converted", "Lost")

    # 1. Completely different product/service categories -> immediate different row!
    if old_fam and new_fam and old_fam != new_fam:
        return True, 0

    # Match score when same or compatible product family
    score = 0
    if old_fam and new_fam and old_fam == new_fam:
        score += 10
    if old_qty_d and new_qty_d and old_qty_d == new_qty_d:
        score += 6
    if old_qual and new_qual and (old_qual in new_qual or new_qual in old_qual):
        score += 4
    if old_rate_d and new_rate_d and old_rate_d == new_rate_d:
        score += 3
    if old_due and new_due and old_due == new_due:
        score += 2

    # 2. Closed order + fresh concrete requirement -> new row
    if is_closed_stage and (new_qty_d or new_fam or new_qual):
        return True, 0

    # 3. Same product family, check whether it's an explicit new/separate order or conflicting quantities/specs
    qty_changed = bool(old_qty_d and new_qty_d and old_qty_d != new_qty_d)
    qual_changed = bool(old_qual and new_qual and old_qual not in new_qual and new_qual not in old_qual)
    due_changed = bool(old_due and new_due and old_due != new_due)

    if is_explicit_new and (qty_changed or qual_changed or not old_qty_d or new_fam != old_fam):
        return True, 0

    if not is_revision:
        if is_additive and (qty_changed or qual_changed):
            return True, 0
        if qty_changed and (qual_changed or due_changed):
            return True, 0
        # Different quantity on an already-specified order (with non-empty rate or quality or due date)
        if qty_changed and (old_qual or old_rate_d or old_due) and not (old_rate_d and new_rate_d and old_rate_d == new_rate_d):
            return True, 0

    return False, max(score, 1)


def pick_order_target(
    existing_orders: list[dict[str, Any]],
    incoming_fields: dict[str, Any],
    message_text: str = "",
) -> tuple[str, dict[str, Any] | None, int]:
    """
    Decide whether an incoming message continues an existing order row or creates a separate row.
    Returns: ("create_new", None, next_order_number) | ("update_existing", target_row, target_order_number)
    """
    if not existing_orders:
        return "create_new", None, 1

    max_order_num = max(int(r.get("order_number") or 1) for r in existing_orders)
    if not _has_concrete_order_fields(incoming_fields):
        # Continuation / general chat / ping -> stays on latest order row
        return "update_existing", existing_orders[0], int(existing_orders[0].get("order_number") or 1)

    best_row: dict[str, Any] | None = None
    best_score = -1
    for row in existing_orders:
        conflict, match_score = _orders_conflict_for_split(row, incoming_fields, message_text)
        if not conflict and match_score > best_score:
            best_score = match_score
            best_row = row

    if best_row is not None:
        return "update_existing", best_row, int(best_row.get("order_number") or 1)

    return "create_new", None, max_order_num + 1


async def upsert_contact_order_lead(
    conn: Any,
    *,
    contact_id: str,
    source: str = "whatsapp",
    score: str = "Cold",
    stage: str = "Interested",
    followup_plan: str | None = None,
    product_interest: str | None = None,
    service_needed: str | None = None,
    client_name: str | None = None,
    sender_name: str | None = None,
    quantity: str | None = None,
    order_size: str | None = None,
    rate: str | None = None,
    quality: str | None = None,
    target_date: str | None = None,
    delivery_through: str | None = None,
    latest_intent: str | None = None,
    latest_sentiment: str | None = None,
    keywords: list[str] | Any = None,
    urgency: str | None = None,
    insight_summary: str | None = None,
    notes: str | None = None,
    next_followup_at: Any = None,
    message_text: str = "",
    message_count: int | None = None,
    inbound_count: int | None = None,
    outbound_count: int | None = None,
    inc_message_count: int = 0,
    inc_inbound_count: int = 0,
    inc_outbound_count: int = 0,
    last_interaction_at: Any = None,
    preserve_paused_existing: bool = True,
    explicit_order_number: int | None = None,
    mark_synced: bool = False,
) -> dict[str, Any]:
    """
    Create a new row immediately when an order differs from existing orders,
    or update the matching existing order while keeping paused chat data intact.
    """
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT opted_out, bot_paused_until FROM contacts WHERE id = %s",
            (contact_id,),
        )
        contact_row = await cur.fetchone() or {}
        paused_now = bool(preserve_paused_existing and is_chat_paused(contact_row.get("bot_paused_until")))

        await cur.execute(
            """
            SELECT *
            FROM leads
            WHERE contact_id = %s
            ORDER BY COALESCE(order_number, 1) DESC, COALESCE(last_interaction_at, updated_at) DESC
            """,
            (contact_id,),
        )
        existing_orders = await cur.fetchall()

    incoming_spec = {
        "service_needed": service_needed or product_interest,
        "product_interest": product_interest or service_needed,
        "order_quantity": quantity,
        "quantity": quantity,
        "order_size": order_size,
        "rate": rate,
        "quality": quality,
        "time_due": target_date,
        "target_date": target_date,
        "delivery_through": delivery_through,
        "client_name": client_name,
    }

    if explicit_order_number is not None:
        target_row = next((r for r in existing_orders if int(r.get("order_number") or 1) == explicit_order_number), None)
        if target_row is not None:
            action = "update_existing"
            order_number = explicit_order_number
        else:
            action = "create_new"
            order_number = explicit_order_number
    else:
        action, target_row, order_number = pick_order_target(existing_orders, incoming_spec, message_text=message_text)

    if message_count is None:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    COUNT(*) AS total_cnt,
                    SUM(CASE WHEN direction = 'inbound' THEN 1 ELSE 0 END) AS in_cnt,
                    SUM(CASE WHEN direction = 'outbound' THEN 1 ELSE 0 END) AS out_cnt,
                    MAX(sent_at) AS max_ts
                FROM messages
                WHERE contact_id = %s
                """,
                (contact_id,),
            )
            cnt_row = await cur.fetchone() or {}
        total_cnt = int(cnt_row.get("total_cnt") or 0)
        in_cnt = int(cnt_row.get("in_cnt") or 0)
        out_cnt = int(cnt_row.get("out_cnt") or 0)
        if last_interaction_at is None:
            last_interaction_at = cnt_row.get("max_ts")
    else:
        total_cnt = int(message_count)
        in_cnt = int(inbound_count or 0)
        out_cnt = int(outbound_count or 0)

    clean_score = score if score in ("Hot", "Warm", "Cold") else "Cold"
    clean_stage = stage if stage in ("Interested", "Negotiating", "Converted", "Lost") else "Interested"
    clean_plan = followup_plan or followup_plan_for(clean_score)
    clean_svc = _clean(service_needed) or _clean(product_interest) or None
    clean_prod = _clean(product_interest) or clean_svc
    kw_list = list(keywords) if isinstance(keywords, (list, tuple)) else []

    if action == "create_new" or target_row is None:
        o_key = build_order_key(order_number, clean_svc or clean_prod)
        o_label = build_order_label(order_number, clean_svc or clean_prod, quantity)
        sync_expr = "NOW()" if mark_synced else "NULL"
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                INSERT INTO leads (
                    contact_id, order_number, order_key, order_label, source, score, stage,
                    followup_plan, product_interest, service_needed, client_name, sender_name,
                    quantity, order_size, rate, quality, target_date, delivery_through,
                    latest_intent, latest_sentiment, keywords, urgency, insight_summary,
                    notes, next_followup_at, message_count, inbound_count, outbound_count,
                    last_interaction_at, last_synced_at
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    COALESCE(%s, NOW()), {sync_expr}
                )
                RETURNING id, order_number, order_key, order_label, score, stage
                """,
                (
                    contact_id,
                    order_number,
                    o_key,
                    o_label,
                    source or "whatsapp",
                    clean_score,
                    clean_stage,
                    clean_plan,
                    clean_prod,
                    clean_svc,
                    _clean(client_name) or None,
                    _clean(sender_name) or None,
                    _clean(quantity) or None,
                    _clean(order_size) or None,
                    _clean(rate) or None,
                    _clean(quality) or None,
                    _clean(target_date) or None,
                    _clean(delivery_through) or None,
                    _clean(latest_intent) or None,
                    _clean(latest_sentiment) or "neutral",
                    kw_list,
                    urgency if urgency in ("low", "medium", "high") else None,
                    _clean(insight_summary) or None,
                    _clean(notes) or None,
                    next_followup_at,
                    max(total_cnt, inc_message_count),
                    max(in_cnt, inc_inbound_count),
                    max(out_cnt, inc_outbound_count),
                    last_interaction_at,
                ),
            )
            created = await cur.fetchone() or {}
        return {
            "action": "created_new_order",
            "lead_id": str(created.get("id") or ""),
            "order_number": order_number,
            "order_label": o_label,
            "paused_preserved": False,
        }

    # Updating matching existing order row
    lead_id = str(target_row["id"])
    new_total_cnt = (
        int(target_row.get("message_count") or 0) + inc_message_count
        if inc_message_count > 0
        else max(total_cnt, int(target_row.get("message_count") or 0))
    )
    new_in_cnt = (
        int(target_row.get("inbound_count") or 0) + inc_inbound_count
        if inc_inbound_count > 0
        else max(in_cnt, int(target_row.get("inbound_count") or 0))
    )
    new_out_cnt = (
        int(target_row.get("outbound_count") or 0) + inc_outbound_count
        if inc_outbound_count > 0
        else max(out_cnt, int(target_row.get("outbound_count") or 0))
    )

    if paused_now:
        # Chat is paused: keep all existing order/lead data intact and only advance engagement metadata!
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE leads
                SET message_count = %s,
                    inbound_count = %s,
                    outbound_count = %s,
                    last_interaction_at = COALESCE(%s, last_interaction_at, NOW()),
                    updated_at = NOW()
                WHERE id = %s
                """,
                (new_total_cnt, new_in_cnt, new_out_cnt, last_interaction_at, lead_id),
            )
        return {
            "action": "paused_continued_existing",
            "lead_id": lead_id,
            "order_number": int(target_row.get("order_number") or 1),
            "order_label": target_row.get("order_label") or build_order_label(
                int(target_row.get("order_number") or 1),
                target_row.get("service_needed") or target_row.get("product_interest"),
                target_row.get("quantity"),
            ),
            "paused_preserved": True,
        }

    rank = {"Cold": 0, "Warm": 1, "Hot": 2}
    prev_score = str(target_row.get("score") or "Cold")
    merged_score = clean_score if rank.get(clean_score, 0) >= rank.get(prev_score, 0) else prev_score
    merged_plan = followup_plan_for(merged_score)

    def _pick_svc(incoming_val: str | None, old_val: str | None) -> str | None:
        inc_c = _clean(incoming_val)
        old_c = _clean(old_val)
        if inc_c and not _is_generic_service(inc_c):
            return inc_c
        return old_c or inc_c or None

    merged_svc = _pick_svc(clean_svc, target_row.get("service_needed"))
    merged_prod = _pick_svc(clean_prod, target_row.get("product_interest")) or merged_svc
    merged_qty = _clean(quantity) or target_row.get("quantity")
    o_num = int(target_row.get("order_number") or 1)
    o_key = build_order_key(o_num, merged_svc or merged_prod)
    o_label = build_order_label(o_num, merged_svc or merged_prod, merged_qty)

    old_kws = target_row.get("keywords") or []
    if not isinstance(old_kws, list):
        old_kws = []
    merged_kws = list(dict.fromkeys([*old_kws, *kw_list]))[:12]

    sync_clause = ", last_synced_at = NOW()" if mark_synced else ""
    async with conn.cursor() as cur:
        await cur.execute(
            f"""
            UPDATE leads
            SET order_key = %s,
                order_label = %s,
                score = %s,
                followup_plan = %s,
                product_interest = COALESCE(%s, product_interest),
                service_needed = COALESCE(%s, service_needed),
                client_name = COALESCE(%s, client_name),
                sender_name = COALESCE(%s, sender_name),
                quantity = COALESCE(%s, quantity),
                order_size = COALESCE(%s, order_size),
                rate = COALESCE(%s, rate),
                quality = COALESCE(%s, quality),
                target_date = COALESCE(%s, target_date),
                delivery_through = COALESCE(%s, delivery_through),
                latest_intent = COALESCE(%s, latest_intent),
                latest_sentiment = COALESCE(%s, latest_sentiment),
                keywords = %s,
                urgency = COALESCE(%s, urgency),
                insight_summary = COALESCE(%s, insight_summary),
                notes = COALESCE(NULLIF(notes, ''), %s),
                next_followup_at = COALESCE(%s, next_followup_at),
                message_count = %s,
                inbound_count = %s,
                outbound_count = %s,
                last_interaction_at = COALESCE(%s, last_interaction_at, NOW()),
                updated_at = NOW()
                {sync_clause}
            WHERE id = %s
            """,
            (
                o_key,
                o_label,
                merged_score,
                merged_plan,
                merged_prod,
                merged_svc,
                _clean(client_name) or None,
                _clean(sender_name) or None,
                _clean(quantity) or None,
                _clean(order_size) or None,
                _clean(rate) or None,
                _clean(quality) or None,
                _clean(target_date) or None,
                _clean(delivery_through) or None,
                _clean(latest_intent) or None,
                _clean(latest_sentiment) or None,
                merged_kws,
                urgency if urgency in ("low", "medium", "high") else None,
                _clean(insight_summary) or None,
                _clean(notes) or None,
                next_followup_at,
                new_total_cnt,
                new_in_cnt,
                new_out_cnt,
                last_interaction_at,
                lead_id,
            ),
        )

    return {
        "action": "updated_existing_order",
        "lead_id": lead_id,
        "order_number": o_num,
        "order_label": o_label,
        "paused_preserved": False,
    }
