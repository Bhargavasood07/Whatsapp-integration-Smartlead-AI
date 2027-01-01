"""Hybrid reply rule engine (deterministic code rules, not just model confidence)."""

from app.config import settings
from app.schemas import GeminiAnalysis

AUTO = {"faq", "shipping", "hours", "catalog", "greeting", "delivery_areas"}
DRAFT_ALWAYS = {"pricing", "quote", "discount", "custom_order", "delivery_date", "other"}
OWNER_ONLY = {"complaint", "payment", "human_request", "refund", "abuse"}


def decide(
    mode: str,
    r: GeminiAnalysis,
    in_window: bool,
    paused: bool,
    *,
    opted_out: bool = False,
    hourly_auto_count: int = 0,
    has_grounded_facts: bool = True,
    auto_send_enabled: bool | None = None,
    auto_send_threshold: float | None = None,
    hourly_cap: int | None = None,
) -> str:
    """
    Returns one of: 'skip', 'alert_owner', 'template_draft', 'send', 'draft'.

    - Keeps signature compatible with the implementation plan's decide(mode, r, in_window, paused).
    - Adds opt-out, hourly cap, and grounded-facts safety checks.
    """
    if paused or opted_out:
        return "skip"
    if r.intent in OWNER_ONLY:
        return "alert_owner"
    if not in_window:
        return "template_draft"

    enabled = settings.auto_send_enabled if auto_send_enabled is None else auto_send_enabled
    threshold = (
        settings.auto_send_threshold if auto_send_threshold is None else auto_send_threshold
    )
    cap = settings.auto_reply_hourly_cap if hourly_cap is None else hourly_cap

    if (
        mode != "manual"
        and enabled
        and not r.needs_human
        and r.intent in AUTO
        and r.intent not in DRAFT_ALWAYS
        and r.confidence >= threshold
        and hourly_auto_count < cap
        and (has_grounded_facts or r.intent == "greeting")
    ):
        return "send"
    return "draft"
