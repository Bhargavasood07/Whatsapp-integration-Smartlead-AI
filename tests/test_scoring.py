from datetime import datetime, timezone

from app.schemas import GeminiAnalysis, LeadDetails
from app.services.scoring import compute_lead_score, followup_plan_for
from app.services.takeover import is_opt_out_message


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
