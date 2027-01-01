from datetime import datetime, timedelta, timezone

from app.schemas import GeminiAnalysis, LeadDetails, MarketingAnalysis
from app.services.scoring import compute_lead_score, compute_marketing_score, followup_plan_for
from app.services.takeover import is_chat_paused, is_opt_out_message, is_within_customer_window


def test_hot_lead_on_order_or_pay_intent():
    analysis = GeminiAnalysis(
        intent="payment",
        lead_details=LeadDetails(asks_to_order_or_pay=True),
    )
    score, followup = compute_lead_score(analysis, "Please send UPI link to pay now")
    assert score == "Hot"
    assert (followup - datetime.now(timezone.utc)).total_seconds() < 60


def test_hot_lead_when_quantity_and_date_present():
    analysis = GeminiAnalysis(
        intent="custom_order",
        lead_details=LeadDetails(quantity="50 boxes", target_date="2027-01-15"),
    )
    score, _ = compute_lead_score(analysis, "Need 50 boxes by 15 Jan")
    assert score == "Hot"


def test_warm_lead_on_price_or_customisation():
    analysis = GeminiAnalysis(
        intent="pricing",
        lead_details=LeadDetails(asks_price=True),
    )
    score, followup = compute_lead_score(analysis, "What is the price of gift hampers?")
    assert score == "Warm"
    hours_ahead = (followup - datetime.now(timezone.utc)).total_seconds() / 3600
    assert 19 <= hours_ahead <= 20.1


def test_cold_lead_on_general_browsing():
    analysis = GeminiAnalysis(intent="greeting", sentiment="neutral", keywords=["catalog"])
    score, followup = compute_lead_score(analysis, "Hi, just checking your catalog")
    assert score == "Cold"
    assert followup_plan_for("Hot") == "Priority Follow-up"
    assert followup_plan_for("Warm") == "Regular Follow-up"
    assert followup_plan_for("Cold") == "Long-Term Nurturing"
    days_ahead = (followup - datetime.now(timezone.utc)).total_seconds() / 86400
    assert 2.9 <= days_ahead <= 3.1


def test_opt_out_detection():
    assert is_opt_out_message("STOP") is True
    assert is_opt_out_message("stop messages.") is True
    assert is_opt_out_message("Unsubscribe!") is True
    assert is_opt_out_message("Can you stop by my office tomorrow?") is False


def test_takeover_accepts_iso_string_timestamps():
    recent_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_iso = (datetime.now(timezone.utc) - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")

    assert is_within_customer_window(recent_iso) is True
    assert is_within_customer_window(old_iso) is False
    assert is_chat_paused(future_iso) is True
    assert is_chat_paused(recent_iso) is False


def test_marketing_urgency_raises_score():
    high_warm = MarketingAnalysis(
        is_marketing=True,
        intent="pricing",
        urgency="high",
        asks_price=True,
        summary="Urgent price request",
    )
    score, _ = compute_marketing_score(high_warm, "Price urgently?")
    assert score == "Hot"

    med_cold = MarketingAnalysis(
        is_marketing=True,
        intent="catalog",
        urgency="medium",
        summary="Checking festive catalog",
    )
    score2, _ = compute_marketing_score(med_cold, "Can I see catalog?")
    assert score2 == "Warm"
