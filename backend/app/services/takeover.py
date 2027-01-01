"""Opt-out detection and human takeover pause helpers."""

import re
from datetime import datetime, timedelta, timezone

from app.config import settings

_OPT_OUT_RE = re.compile(
    r"^\s*(?:stop|stop\s+all|stop\s+messages|unsubscribe|opt\s*out)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _to_utc_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        dt = value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_opt_out_message(text: str) -> bool:
    return bool(text and _OPT_OUT_RE.match(text.strip()))


def is_chat_paused(bot_paused_until: datetime | str | None, now: datetime | None = None) -> bool:
    dt = _to_utc_datetime(bot_paused_until)
    if dt is None:
        return False
    current = now or datetime.now(timezone.utc)
    return dt > current


def is_within_customer_window(
    last_inbound_at: datetime | str | None,
    window_hours: int | None = None,
    now: datetime | None = None,
) -> bool:
    dt = _to_utc_datetime(last_inbound_at)
    if dt is None:
        return False
    hours = settings.customer_window_hours if window_hours is None else window_hours
    current = now or datetime.now(timezone.utc)
    return (current - dt) <= timedelta(hours=hours)


def pause_until(hours: int | None = None) -> datetime:
    duration = settings.human_pause_hours if hours is None else hours
    return datetime.now(timezone.utc) + timedelta(hours=duration)
