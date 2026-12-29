"""Seeds realistic O-Mission Crafting MVP preview data into local Postgres.

Includes full 9-category MVP fields:
  - Lead details (name, phone, ID, source)
  - Chat history (incoming & manual outgoing WhatsApp messages)
  - Customer interest & requirements
  - Text analysis (intent, sentiment, keywords)
  - Lead classification (Hot / Warm / Cold) & follow-up plans
  - Engagement metrics (message_count, last_interaction_at)
  - Conversion stages (Interested, Negotiating, Converted, Lost)
  - Owner business notes
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import psycopg  # noqa: E402

from app.config import settings  # noqa: E402


def main() -> None:
    db_url = settings.database_url or os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is not configured.")

    now = datetime.now(timezone.utc)

    contacts = [
        {
            "phone": "+919800000101",
            "name": "Priya Sharma",
            "opted_out": False,
            "source": "whatsapp",
            "score": "Hot",
            "stage": "Negotiating",
            "interest": "50 Custom Wedding Gift Boxes (Gold Foil Monogram)",
            "qty": "50",
            "target_date": "2027-01-20",
            "intent": "custom_order",
            "sentiment": "urgent",
            "keywords": ["wedding boxes", "gold foil", "50 units", "upi"],
            "fu_status": "pending",
            "fu_plan": "Priority Follow-up",
            "notes": "Owner sent sample pricing manually; waiting for advance UPI screenshot.",
            "in_wamid": "demo_msg_101",
            "in_body": "Hi, we want to place an order for 50 custom gift boxes by 20 Jan. Please share UPI details to pay the advance.",
            "out_wamid": "demo_out_101",
            "out_body": "Hi Priya! Sharing our UPI ID shortly along with the gold foil sample mockup for 50 boxes.",
        },
        {
            "phone": "+919800000102",
            "name": "Rohan Verma",
            "opted_out": False,
            "source": "whatsapp",
            "score": "Warm",
            "stage": "Interested",
            "interest": "25 Corporate Hampers with Logo Engraving",
            "qty": "25",
            "target_date": None,
            "intent": "pricing",
            "sentiment": "positive",
            "keywords": ["corporate hampers", "logo engraving", "bulk quote", "25 units"],
            "fu_status": "scheduled",
            "fu_plan": "Regular Follow-up",
            "notes": "Requested bulk quote for Q1 corporate gifting.",
            "in_wamid": "demo_msg_102",
            "in_body": "Hello! What is the price for 25 customised wooden hampers with our company logo?",
            "out_wamid": "demo_out_102",
            "out_body": "Hello Rohan! We do laser engraving on wooden hampers. Let me send the 25-unit rate card.",
        },
        {
            "phone": "+919800000103",
            "name": "Ananya Iyer",
            "opted_out": False,
            "source": "whatsapp",
            "score": "Cold",
            "stage": "Interested",
            "interest": "Catalog & Bengaluru Delivery",
            "qty": None,
            "target_date": None,
            "intent": "hours",
            "sentiment": "neutral",
            "keywords": ["working hours", "bengaluru", "delivery", "catalog"],
            "fu_status": "pending",
            "fu_plan": "Long-Term Nurturing",
            "notes": "General browsing inquiry — add to monthly catalog broadcast if opted in.",
            "in_wamid": "demo_msg_103",
            "in_body": "Hi, what are your working hours and do you deliver to Bengaluru?",
            "out_wamid": None,
            "out_body": None,
        },
        {
            "phone": "+919800000104",
            "name": "Vikram Mehta",
            "opted_out": False,
            "source": "whatsapp",
            "score": "Hot",
            "stage": "Negotiating",
            "interest": "Order #OM-214 Damaged Lid Replacement",
            "qty": "1",
            "target_date": None,
            "intent": "complaint",
            "sentiment": "negative",
            "keywords": ["damaged", "refund", "cracked lid", "replacement"],
            "fu_status": "overdue",
            "fu_plan": "Priority Follow-up",
            "notes": "Owner called directly to arrange free replacement box.",
            "in_wamid": "demo_msg_104",
            "in_body": "My parcel arrived with a cracked lid. I want a refund or speak to the owner directly!",
            "out_wamid": "demo_out_104",
            "out_body": "Extremely sorry about that Vikram! Sending a free replacement box today.",
        },
        {
            "phone": "+919800000105",
            "name": "Neha Kapoor",
            "opted_out": False,
            "source": "export",
            "score": "Hot",
            "stage": "Converted",
            "interest": "10 Handmade Festive Hampers",
            "qty": "10",
            "target_date": "2026-12-31",
            "intent": "payment",
            "sentiment": "positive",
            "keywords": ["festive hamper", "confirmed", "ribbon", "paid"],
            "fu_status": "completed",
            "fu_plan": "Priority Follow-up",
            "notes": "Order confirmed and advance received.",
            "in_wamid": "demo_msg_105",
            "in_body": "Paid the advance! Please go ahead with maroon ribbon for all 10 hampers.",
            "out_wamid": "demo_echo_105",
            "out_body": "Received with thanks Neha! All 10 hampers will be finished with maroon ribbon.",
        },
        {
            "phone": "+919800000106",
            "name": "Arjun Nair",
            "opted_out": True,
            "source": "whatsapp",
            "score": "Cold",
            "stage": "Lost",
            "interest": "Festive Candles",
            "qty": None,
            "target_date": None,
            "intent": "other",
            "sentiment": "neutral",
            "keywords": ["stop", "candles", "opt-out"],
            "fu_status": "completed",
            "fu_plan": "Long-Term Nurturing",
            "notes": "Opted out via STOP.",
            "in_wamid": "demo_msg_106",
            "in_body": "STOP",
            "out_wamid": None,
            "out_body": None,
        },
    ]

    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            for idx, c in enumerate(contacts):
                inbound_at = now - timedelta(minutes=25 + idx * 40)
                outbound_at = inbound_at + timedelta(minutes=5)
                has_out = bool(c["out_body"])
                last_at = outbound_at if has_out else inbound_at
                msg_count = 2 if has_out else 1
                out_count = 1 if has_out else 0

                cur.execute(
                    """
                    INSERT INTO contacts (phone, name, opted_out, last_inbound_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (phone) DO UPDATE SET name = EXCLUDED.name, opted_out = EXCLUDED.opted_out
                    RETURNING id
                    """,
                    (c["phone"], c["name"], c["opted_out"], inbound_at),
                )
                contact_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO messages (wamid, contact_id, direction, source, body, delivery_status, sent_at)
                    VALUES (%s, %s, 'inbound', 'live', %s, 'delivered', %s)
                    ON CONFLICT (wamid) DO NOTHING
                    RETURNING id
                    """,
                    (c["in_wamid"], contact_id, c["in_body"], inbound_at),
                )
                in_row = cur.fetchone()
                if not in_row:
                    cur.execute("SELECT id FROM messages WHERE wamid = %s", (c["in_wamid"],))
                    in_row = cur.fetchone()

                if has_out and c["out_wamid"]:
                    cur.execute(
                        """
                        INSERT INTO messages (wamid, contact_id, direction, source, body, delivery_status, sent_at)
                        VALUES (%s, %s, 'outbound', 'echo', %s, 'read', %s)
                        ON CONFLICT (wamid) DO NOTHING
                        """,
                        (c["out_wamid"], contact_id, c["out_body"], outbound_at),
                    )

                followup = (
                    now
                    if c["score"] == "Hot"
                    else (now + timedelta(hours=20) if c["score"] == "Warm" else now + timedelta(days=3))
                )
                cur.execute(
                    """
                    INSERT INTO leads (
                        contact_id, source, score, stage, product_interest, quantity, target_date,
                        latest_intent, latest_sentiment, keywords,
                        message_count, inbound_count, outbound_count, last_interaction_at,
                        followup_status, followup_plan, notes, next_followup_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (contact_id) DO UPDATE SET
                        source = EXCLUDED.source,
                        score = EXCLUDED.score,
                        stage = EXCLUDED.stage,
                        product_interest = EXCLUDED.product_interest,
                        quantity = EXCLUDED.quantity,
                        target_date = EXCLUDED.target_date,
                        latest_intent = EXCLUDED.latest_intent,
                        latest_sentiment = EXCLUDED.latest_sentiment,
                        keywords = EXCLUDED.keywords,
                        message_count = GREATEST(leads.message_count, EXCLUDED.message_count),
                        inbound_count = GREATEST(leads.inbound_count, EXCLUDED.inbound_count),
                        outbound_count = GREATEST(leads.outbound_count, EXCLUDED.outbound_count),
                        last_interaction_at = COALESCE(leads.last_interaction_at, EXCLUDED.last_interaction_at),
                        followup_status = EXCLUDED.followup_status,
                        followup_plan = EXCLUDED.followup_plan,
                        notes = EXCLUDED.notes,
                        next_followup_at = EXCLUDED.next_followup_at
                    """,
                    (
                        contact_id,
                        c["source"],
                        c["score"],
                        c["stage"],
                        c["interest"],
                        c["qty"],
                        c["target_date"],
                        c["intent"],
                        c["sentiment"],
                        c["keywords"],
                        msg_count,
                        out_count,
                        last_at,
                        c["fu_status"],
                        c["fu_plan"],
                        c["notes"],
                        followup,
                    ),
                )

                if in_row:
                    cur.execute(
                        """
                        INSERT INTO text_analyses (
                            message_id, contact_id, intent, sentiment, keywords,
                            product_interest, requirements, summary, confidence, lead_score
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0.92, %s)
                        ON CONFLICT (message_id) DO UPDATE SET
                            intent = EXCLUDED.intent,
                            sentiment = EXCLUDED.sentiment,
                            keywords = EXCLUDED.keywords,
                            product_interest = EXCLUDED.product_interest,
                            summary = EXCLUDED.summary,
                            lead_score = EXCLUDED.lead_score
                        """,
                        (
                            in_row[0],
                            contact_id,
                            c["intent"],
                            c["sentiment"],
                            c["keywords"],
                            c["interest"],
                            c["notes"],
                            c["notes"],
                            c["score"],
                        ),
                    )

                cur.execute(
                    """
                    INSERT INTO customer_memory (contact_id, summary, requirement)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (contact_id) DO UPDATE SET summary = EXCLUDED.summary, requirement = EXCLUDED.requirement
                    """,
                    (contact_id, c["notes"], c["interest"]),
                )
        conn.commit()
    print("Seeded O-Mission Crafting MVP contacts, chat histories, text analyses, and follow-ups.")


if __name__ == "__main__":
    main()
