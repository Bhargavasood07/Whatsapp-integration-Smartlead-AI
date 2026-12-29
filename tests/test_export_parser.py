import math

from app.logging_utils import mask_pii
from app.services.gemini import normalize_vector
from import_export_txt import parse_export_text, redact_pii


def test_parse_android_export_and_redact_pii():
    sample = (
        "12/12/2026, 10:15 am - Customer: Hi! My number is +91 98765 43210 and email is test@example.com\n"
        "Please ship to Flat No 4B, Sector 18, Noida 201301\n"
        "12/12/2026, 10:18 am - O-Mission Crafting: Thanks! We will share details shortly.\n"
    )
    msgs = parse_export_text(sample, owner_name="O-Mission Crafting")
    assert len(msgs) == 2
    assert msgs[0]["direction"] == "inbound"
    assert "98765" not in msgs[0]["body"]
    assert "test@example.com" not in msgs[0]["body"]
    assert "201301" not in msgs[0]["body"]
    assert "[PHONE]" in msgs[0]["body"]
    assert "[EMAIL]" in msgs[0]["body"]
    assert msgs[1]["direction"] == "outbound"
    assert msgs[0]["wamid"].startswith("export:")


def test_parse_ios_export():
    sample = "[12/12/26, 10:15:30 AM] Customer: Hello, do you ship to Pune?\n"
    msgs = parse_export_text(sample, owner_name="O-Mission Crafting")
    assert len(msgs) == 1
    assert msgs[0]["direction"] == "inbound"
    assert "Pune" in msgs[0]["body"]


def test_mask_pii_for_logs():
    masked = mask_pii("Message from +91-9811122233 email a@b.co pin 110001")
    assert "9811122233" not in masked
    assert "a@b.co" not in masked
    assert "110001" not in masked
    assert redact_pii("call 9876543210") == "call [PHONE]"


def test_normalize_vector_unit_length():
    vec = normalize_vector([3.0, 4.0])
    length = math.sqrt(sum(v * v for v in vec))
    assert math.isclose(length, 1.0, rel_tol=1e-6)
