"""Structured WhatsApp order & qualification field extractor (Hot/Warm/Cold + 9 order attributes)."""

from __future__ import annotations

import re
from typing import Any


_QTY_RE = re.compile(
    r"\b(\d+(?:,\d{3})?)\s+(?:[a-zA-Z-]+\s+){0,6}(boxes|hampers|units|pcs|pieces|sets|packs|cartons|kits|kg|kgs|grams|g|items)\b",
    re.IGNORECASE,
)
_QTY_ALT_RE = re.compile(
    r"\b(?:qty|quantity|order\s+(?:of|for)|need)\s*[:=-]?\s*(\d{1,6})\b(?!\s*(?:₹|rs\.?|inr|\$|usd|eur|/|-))",
    re.IGNORECASE,
)
_RATE_RE = re.compile(
    r"(?:(?:₹|\$)\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:/|per)\s*[a-zA-Z]+)?|"
    r"\b(?:rs\.?|inr|usd|eur)\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:/|per)\s*[a-zA-Z]+)?|"
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:/|per)\s*(?:box|hamper|pc|piece|unit|set|pack|kg|item)\b|"
    r"\b(?:rate|price|budget|quote)\s*(?:is|of|around|under|at|:)?\s*(?:₹|\$|\b(?:rs\.?|inr|usd)\b)?\s*\d[\d,]*k?\b)",
    re.IGNORECASE,
)
_DUE_RE = re.compile(
    r"\b("
    r"\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
    r"(?:\s+\d{4})?"
    r"|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?"
    r"|(?:next|this)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)"
    r"|(?:by\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|today|eod)"
    r"|within\s+\d+\s*(?:days?|hours?|weeks?)"
    r")\b",
    re.IGNORECASE,
)
_DIM_RE = re.compile(
    r"\b(\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?(?:\s*[x×*]\s*\d+(?:\.\d+)?)?\s*(?:inch|inches|in|cm|mm|ft)?)\b",
    re.IGNORECASE,
)
_CLIENT_RE = re.compile(
    r"\b(?:client|company|for\s+client|on\s+behalf\s+of|customer)\s*[:=-]?\s*([A-Z][A-Za-z0-9 .&'-]{1,40})|"
    r"\bfor\s+([A-Z][A-Za-z0-9&'.-]+(?:\s+[A-Z][A-Za-z0-9&'.-]+){0,2})(?=\s+(?:at|due|via|on|by|with|in|@)\b|[,.]|$)",
)

_QUALITY_TERMS: tuple[tuple[str, str], ...] = (
    ("premium", "Premium"),
    ("luxury", "Luxury"),
    ("gold foil", "Gold Foil"),
    ("foil", "Foil Finish"),
    ("rigid", "Rigid Board"),
    ("velvet", "Velvet Finish"),
    ("matte", "Matte Finish"),
    ("glossy", "Glossy Finish"),
    ("magnetic", "Magnetic Lid"),
    ("wooden", "Wooden"),
    ("acrylic", "Acrylic"),
    ("mdf", "MDF"),
    ("kraft", "Kraft"),
    ("eco", "Eco-Friendly"),
    ("standard", "Standard"),
    ("custom", "Customised"),
    ("heavy", "Heavy Duty"),
)

_DELIVERY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("blue dart", "BlueDart Courier"),
    ("bluedart", "BlueDart Courier"),
    ("dtdc", "DTDC Courier"),
    ("delhivery", "Delhivery"),
    ("shiprocket", "Shiprocket"),
    ("porter", "Porter Local Delivery"),
    ("dunzo", "Dunzo Local"),
    ("uber connect", "Uber Connect"),
    ("speed post", "India Speed Post"),
    ("india post", "India Post"),
    ("fedex", "FedEx Express"),
    ("dhl", "DHL Express"),
    ("self pickup", "Self Pickup"),
    ("self-pickup", "Self Pickup"),
    ("pick up", "Pickup"),
    ("pickup", "Self Pickup"),
    ("air", "Air Express Courier"),
    ("pan india", "Pan-India Courier"),
    ("pan-india", "Pan-India Courier"),
    ("courier", "Courier Partner"),
    ("home delivery", "Doorstep Delivery"),
    ("deliver", "Courier / Doorstep Delivery"),
    ("shipping", "Courier Shipping"),
    ("ship", "Courier Shipping"),
)


def _extract_order_size(text: str, quantity_str: str | None) -> str | None:
    lower = text.lower()
    dim = _DIM_RE.search(text)
    explicit_tier = None
    for kw, label in (
        ("jumbo", "Jumbo"),
        ("extra large", "Extra Large"),
        ("xl", "XL"),
        ("large size", "Large"),
        ("medium size", "Medium"),
        ("small size", "Small"),
        ("mini", "Mini"),
        ("bulk order", "Bulk"),
        ("bulk", "Bulk"),
        ("sample", "Sample"),
    ):
        if re.search(rf"\b{re.escape(kw)}\b", lower):
            explicit_tier = label
            break

    qty_num: int | None = None
    if quantity_str:
        digits = "".join(ch for ch in quantity_str if ch.isdigit())
        if digits.isdigit():
            qty_num = int(digits)

    qty_tier = None
    if qty_num is not None:
        if qty_num >= 100:
            qty_tier = f"Bulk ({qty_num} units)"
        elif qty_num >= 50:
            qty_tier = f"Large ({qty_num} units)"
        elif qty_num >= 15:
            qty_tier = f"Medium ({qty_num} units)"
        else:
            qty_tier = f"Small ({qty_num} units)"

    parts: list[str] = []
    if dim:
        parts.append(dim.group(1).strip())
    if explicit_tier:
        parts.append(explicit_tier)
    elif qty_tier:
        parts.append(qty_tier)
    return " · ".join(parts) if parts else None


def _extract_service_needed(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("t-shirt", "tshirt", "tee ", "टी-शर्ट", "टीशर्ट", "शर्ट", "shirt", "uniform", "स्टाफ")):
        if any(k in lower for k in ("print", "printing", "प्रिंट", "logo", "custom", "स्टाफ", "staff", "business", "team", "टीम")):
            return "Custom T-Shirt & Apparel Printing"
        return "Custom Apparel & Merchandise"
    if any(k in lower for k in ("mug", "मग", "bottle", "बोतल", "diary", "pen", "keychain")):
        return "Custom Corporate Merchandise"
    if "wedding" in lower and ("hamper" in lower or "gift" in lower):
        return "Custom Wedding Gift Hampers"
    if "corporate" in lower and ("hamper" in lower or "box" in lower or "gift" in lower):
        return "Corporate Gifting & Hampers"
    if "wedding" in lower and "box" in lower:
        return "Custom Wedding Gift Boxes"
    if "hamper" in lower:
        return "Custom Gift Hampers"
    if "packaging" in lower or "box" in lower:
        return "Custom Packaging / Gift Boxes" if "custom" in lower else "Gift Box Manufacturing"
    if "foil" in lower or "logo" in lower or "printing" in lower or "branding" in lower or "प्रिंट" in lower:
        return "Custom Branding & Box Printing"
    if any(w in lower for w in ("refund", "damaged", "replacement", "complaint")):
        return "Order Support / Replacement"
    if any(w in lower for w in ("track", "status", "dispatch")):
        return "Order Tracking Support"
    inq_m = re.search(
        r"\b(?:enquir(?:y|ies)|inquir(?:y|ies)|query|interested\s+in)\s+(?:about|for|of|on)?\s*(?:the\s+)?([a-zA-Z][a-zA-Z0-9 &-]{2,30})",
        text,
        re.IGNORECASE,
    )
    if inq_m:
        return f"Product Enquiry ({inq_m.group(1).strip(' ?.!,').title()})"
    if any(w in lower for w in ("catalog", "catalogue", "price", "quote", "rate", "order", "ऑर्डर")):
        return "Custom Gifting & Packaging Quote"
    return "General WhatsApp Inquiry"


def extract_lead_order_fields(
    text: str,
    *,
    sender_name: str | None = None,
    explicit_client_name: str | None = None,
) -> dict[str, Any]:
    """Deterministically extract all lead classification & order attributes from WhatsApp text."""
    raw = (text or "").strip()
    lower = raw.lower()

    qty_m = _QTY_RE.search(raw)
    if qty_m:
        order_quantity = f"{qty_m.group(1)} {qty_m.group(2).lower()}".strip()
        qty_digits = qty_m.group(1).replace(",", "")
    else:
        alt_m = _QTY_ALT_RE.search(raw)
        order_quantity = alt_m.group(1) if alt_m else None
        qty_digits = alt_m.group(1) if alt_m else None

    rate_m = _RATE_RE.search(raw)
    rate = re.sub(r"\s+", " ", rate_m.group(0)).strip() if rate_m else None

    quality_hits: list[str] = []
    for kw, label in _QUALITY_TERMS:
        if kw in lower and label not in quality_hits:
            quality_hits.append(label)
    quality = ", ".join(quality_hits[:3]) if quality_hits else None

    due_m = _DUE_RE.search(raw)
    time_due = re.sub(r"^by\s+", "", due_m.group(1).strip(), flags=re.IGNORECASE) if due_m else None

    delivery_through = None
    for kw, label in _DELIVERY_PATTERNS:
        if re.search(rf"\b{re.escape(kw)}\b", lower):
            delivery_through = label
            break

    clean_sender = (sender_name or "").strip() or None
    if explicit_client_name and explicit_client_name.strip():
        client_name = explicit_client_name.strip()
    else:
        cm = _CLIENT_RE.search(raw)
        candidate = ((cm.group(1) or cm.group(2) or "") if cm else "").strip(" .,-:")
        non_names = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "tomorrow", "today", "next", "this"}
        if candidate and candidate.split()[0].lower() not in non_names:
            client_name = candidate
        else:
            client_name = clean_sender

    order_size = _extract_order_size(raw, qty_digits)
    service_needed = _extract_service_needed(raw)

    # Classification matching SmartLead deterministic rules
    is_complaint = any(w in lower for w in ("refund", "damaged", "complaint", "broken", "cracked"))
    is_human = any(w in lower for w in ("human", "person", "agent", "call me"))
    is_order = any(
        p in lower
        for p in (
            "want to order",
            "place order",
            "place an order",
            "book now",
            "how to pay",
            "send payment",
            "upi",
            "gpay",
            "phonepe",
            "buy now",
            "confirm order",
            "order",
        )
    )
    is_price = any(
        w in lower
        for w in (
            "price",
            "cost",
            "rate",
            "quote",
            "quotation",
            "discount",
            "bulk",
            "moq",
            "custom",
            "budget",
            "enquiry",
            "inquiry",
            "query",
            "प्रिंट",
            "टी-शर्ट",
            "टीशर्ट",
        )
    )

    score = "Cold"
    urgency = "low"
    if is_order or (order_quantity and time_due) or any(w in lower for w in ("urgent", "asap", "immediately")):
        score = "Hot"
        urgency = "high"
    elif is_price or is_complaint or is_human or order_quantity or rate or quality:
        score = "Warm"
        urgency = "high" if is_complaint or is_human else "medium"

    return {
        "score": score,
        "urgency": urgency,
        "client_name": client_name,
        "sender_name": clean_sender,
        "order_quantity": order_quantity or qty_digits,
        "rate": rate,
        "quality": quality,
        "time_due": time_due,
        "order_size": order_size,
        "service_needed": service_needed,
        "delivery_through": delivery_through,
    }
