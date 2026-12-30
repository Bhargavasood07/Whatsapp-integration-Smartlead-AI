"""Deterministic Python lead scoring & follow-up plan mapping."""

from datetime import datetime, timedelta, timezone

from app.schemas import GeminiAnalysis, LeadDetails, LeadScore, MarketingAnalysis

PRICE_OR_CUSTOM_INTENTS = {"pricing", "quote", "discount", "custom_order", "delivery_date"}

FOLLOWUP_PLAN_MAP: dict[LeadScore, str] = {
    "Hot": "Priority Follow-up",
    "Warm": "Regular Follow-up",
    "Cold": "Long-Term Nurturing",
}


def compute_lead_score(analysis: GeminiAnalysis, text: str = "") -> tuple[LeadScore, datetime]:
    """
    Returns (score, next_followup_at) using deterministic business rules:
      - Hot:  asks to order or pay, OR provides both quantity and target date -> Priority Follow-up
      - Warm: asks price/quote/discount/customisation -> Regular Follow-up (within 20h)
      - Cold: general browsing or no reply -> Long-Term Nurturing (after 3 days)
    """
    ld = analysis.lead_details
    lower = (text or "").lower()
    now = datetime.now(timezone.utc)

    has_qty_and_date = bool(ld.quantity and ld.target_date)
    explicit_order_signal = ld.asks_to_order_or_pay or any(
        phrase in lower
        for phrase in (
            "want to order",
            "place an order",
            "place order",
            "book now",
            "how to pay",
            "send payment",
            "upi",
            "gpay",
            "phonepe",
            "buy now",
            "confirm order",
        )
    )

    if explicit_order_signal or has_qty_and_date:
        return "Hot", now

    price_or_custom = (
        ld.asks_price
        or ld.asks_customisation
        or analysis.intent in PRICE_OR_CUSTOM_INTENTS
        or any(
            kw in lower
            for kw in ("price", "cost", "rate", "quote", "custom", "discount", "bulk", "moq")
        )
    )
    if price_or_custom:
        return "Warm", now + timedelta(hours=20)

    return "Cold", now + timedelta(days=3)


def compute_marketing_score(
    analysis: MarketingAnalysis, customer_text: str = ""
) -> tuple[LeadScore, datetime]:
    """Bifurcation: the rules above, with urgency able to raise the result."""
    score, followup = compute_lead_score(
        GeminiAnalysis(
            intent=analysis.intent,
            lead_details=LeadDetails(
                quantity=analysis.quantity,
                target_date=analysis.target_date,
                asks_price=analysis.asks_price,
                asks_customisation=analysis.asks_customisation,
                asks_to_order_or_pay=analysis.asks_to_order_or_pay,
            ),
        ),
        customer_text,
    )
    now = datetime.now(timezone.utc)
    if analysis.urgency == "high" and score == "Warm":
        return "Hot", now
    if analysis.urgency != "low" and score == "Cold":
        return "Warm", now + timedelta(hours=20)
    return score, followup


def followup_plan_for(score: LeadScore) -> str:
    return FOLLOWUP_PLAN_MAP.get(score, "Long-Term Nurturing")
