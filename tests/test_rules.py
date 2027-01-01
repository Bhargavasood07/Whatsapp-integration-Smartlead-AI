from app.schemas import GeminiAnalysis
from app.services.rules import decide


def _make(intent: str, confidence: float = 0.95, needs_human: bool = False) -> GeminiAnalysis:
    return GeminiAnalysis(
        intent=intent,  # type: ignore[arg-type]
        draft_reply="Sample reply",
        confidence=confidence,
        needs_human=needs_human,
    )


def test_paused_or_opted_out_always_skips():
    r = _make("faq")
    assert decide("hybrid", r, True, paused=True, auto_send_enabled=True) == "skip"
    assert decide("hybrid", r, True, paused=False, opted_out=True, auto_send_enabled=True) == "skip"


def test_owner_only_intents_alert_owner():
    for intent in ("complaint", "payment", "human_request", "refund", "abuse"):
        r = _make(intent, confidence=0.99, needs_human=False)
        assert decide("hybrid", r, True, paused=False, auto_send_enabled=True) == "alert_owner"


def test_outside_24h_window_returns_template_draft():
    r = _make("faq")
    assert decide("hybrid", r, in_window=False, paused=False, auto_send_enabled=True) == "template_draft"


def test_auto_send_enabled_for_safe_grounded_intent():
    r = _make("hours", confidence=0.92, needs_human=False)
    assert (
        decide(
            "hybrid",
            r,
            in_window=True,
            paused=False,
            auto_send_enabled=True,
            auto_send_threshold=0.8,
            has_grounded_facts=True,
        )
        == "send"
    )


def test_manual_mode_or_auto_send_disabled_always_drafts():
    r = _make("hours", confidence=0.99)
    assert decide("manual", r, True, False, auto_send_enabled=True) == "draft"
    assert decide("hybrid", r, True, False, auto_send_enabled=False) == "draft"


def test_pricing_custom_and_ungrounded_always_draft():
    for intent in ("pricing", "quote", "discount", "custom_order", "delivery_date"):
        r = _make(intent, confidence=0.99, needs_human=False)
        assert decide("hybrid", r, True, False, auto_send_enabled=True) == "draft"

    faq = _make("faq", confidence=0.99, needs_human=False)
    assert decide("hybrid", faq, True, False, auto_send_enabled=True, has_grounded_facts=False) == "draft"


def test_hourly_auto_reply_cap_falls_back_to_draft():
    r = _make("faq", confidence=0.99)
    assert (
        decide(
            "hybrid",
            r,
            True,
            False,
            auto_send_enabled=True,
            hourly_auto_count=3,
            hourly_cap=3,
        )
        == "draft"
    )
