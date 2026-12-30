"""Seeds realistic sample conversations, AI insights, remarks, and follow-ups for local testing."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import Lead, Message, Remark, SessionLocal, analyse_text_baseline  # noqa: E402


def main() -> None:
    now = datetime.now(timezone.utc)
    samples = [
        {
            "phone": "+919800000101",
            "name": "Priya Sharma",
            "stage": "Negotiating",
            "fu_status": "pending",
            "assigned": "Bhargava",
            "hours_ahead": 2,
            "msgs": [
                ("inbound", "Hi, please send price quotation for 50 custom wedding gift boxes! Urgent order for 20 Jan."),
                ("outbound", "Hi Priya! Sharing our custom box options and quote with you shortly."),
            ],
            "remark": "Requested gold foil monogramming; follow up with final per-box quote.",
        },
        {
            "phone": "+919800000102",
            "name": "Rohan Verma",
            "stage": "Interested",
            "fu_status": "scheduled",
            "assigned": "Bhargava",
            "hours_ahead": 18,
            "msgs": [
                ("inbound", "Hello! Can you share catalog details and custom corporate hamper options?"),
                ("outbound", "Hello Rohan! Sending our corporate gifting catalog PDF now."),
            ],
            "remark": "Interested in 25 corporate hampers for Q1 event.",
        },
        {
            "phone": "+919800000103",
            "name": "Ananya Iyer",
            "stage": "New",
            "fu_status": "pending",
            "assigned": "",
            "hours_ahead": 72,
            "msgs": [
                ("inbound", "Hi there, just checking your store timings."),
            ],
            "remark": "General enquiry — add to regular follow-up list.",
        },
        {
            "phone": "+919800000104",
            "name": "Vikram Mehta",
            "stage": "Negotiating",
            "fu_status": "overdue",
            "assigned": "Bhargava",
            "hours_ahead": -3,
            "msgs": [
                ("inbound", "My order arrived damaged with a problem on the lid, need urgent replacement!"),
                ("outbound", "Very sorry Vikram — dispatching a free replacement today."),
            ],
            "remark": "Priority support escalation handled manually over call.",
        },
        {
            "phone": "+919800000105",
            "name": "Neha Kapoor",
            "stage": "Converted",
            "fu_status": "completed",
            "assigned": "Bhargava",
            "hours_ahead": 48,
            "msgs": [
                ("inbound", "Thanks! Confirmed order and paid for 10 festive hampers."),
                ("outbound", "Thank you Neha! Your order is confirmed and in production."),
            ],
            "remark": "Advance received — order confirmed.",
        },
    ]

    with SessionLocal() as db:
        if db.query(Lead).count() > 0:
            print("Database already contains leads; skipping sample seed.")
            return
        for idx, item in enumerate(samples):
            first_in = next(m[1] for m in item["msgs"] if m[0] == "inbound")
            cat, intent, sent, kws, summary, prod = analyse_text_baseline(first_in)
            lead = Lead(
                phone=item["phone"],
                name=item["name"],
                source="whatsapp",
                category=cat,
                intent=intent,
                sentiment=sent,
                keywords=json.dumps(kws),
                ai_summary=summary,
                product_interest=prod or "Custom Craft Order",
                stage=item["stage"],
                assigned_to=item["assigned"] or None,
                follow_up_status=item["fu_status"],
                next_follow_up=now + timedelta(hours=item["hours_ahead"]),
            )
            db.add(lead)
            db.flush()
            for m_idx, (direction, body) in enumerate(item["msgs"]):
                db.add(
                    Message(
                        whatsapp_message_id=f"sample_{idx}_{m_idx}",
                        lead_id=lead.id,
                        direction=direction,
                        message_type="text",
                        body=body,
                        wa_timestamp=now - timedelta(minutes=30 - m_idx * 5 + idx * 15),
                    )
                )
            db.add(Remark(lead_id=lead.id, text=item["remark"], author="owner"))
        db.commit()
    print("Seeded 5 sample leads with chat history, AI insights, remarks, and follow-ups.")


if __name__ == "__main__":
    main()
