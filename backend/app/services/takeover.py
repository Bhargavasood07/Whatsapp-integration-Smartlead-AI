"""Opt-out detection and human takeover pause helpers."""

import re
from datetime import datetime, timedelta, timezone

from app.config import settings

_OPT_OUT_RE = re.compile(
    r"^\s*(?:stop|stop\s+all|stop\s+messages|unsubscribe|opt\s*out)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def is_opt_out_message(text: str) -> bool:
    return bool(text and _OPT_OUT_RE.match(text.strip()))


def is_chat_paused(bot_paused_until: datetime | None, now: datetime | None = None) -> bool:
    if bot_paused_until is None:
        return False
    current = now or datetime.now(timezone.utc)
    if bot_paused_until.tzinfo is None:
        bot_paused_until = bot_paused_until.replace(tzinfo=timezone.utc)
    return bot_paused_until > current


def is_within_customer_window(
    last_inbound_at: datetime | None,
    window_hours: int | None = None,
    now: datetime | None = None,
) -> bool:
    if last_inbound_at is None:
        return False
    hours = settings.customer_window_hours if window_hours is None else window_hours
    current = now or datetime.now(timezone.utc)
    if last_inbound_at.tzinfo is None:
        last_inbound_at = last_inbound_at.replace(tzinfo=timezone.utc)
    return (current - last_inbound_at) <= timedelta(hours=hours)


def pause_until(hours: int | None = None) -> datetime:
    duration = settings.human_pause_hours if hours is None else hours
    return datetime.now(timezone.utc) + timedelta(hours=duration)
