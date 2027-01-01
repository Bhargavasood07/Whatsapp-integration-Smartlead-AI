"""Shared WhatsApp Business .txt chat export parser and PII redactor."""

import hashlib
import re
from datetime import datetime, timezone

_LINE_ANDROID = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2}(?:\s*[apAP][mM])?)\s*[-–]\s*([^:]+?):\s*(.*)$"
)
_LINE_IOS = re.compile(
    r"^\[(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[apAP][mM])?)\]\s*([^:]+?):\s*(.*)$"
)

_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s\-()]{7,}\d)(?!\w)")
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_PIN_RE = re.compile(r"\b[1-9]\d{5}\b")
_ADDRESS_HINT_RE = re.compile(
    r"(?i)\b(house\s*no|flat\s*no|plot\s*no|sector|street|road|lane|nagar|colony|apartments?|building)\b[^.\n]{0,80}"
)


def redact_pii(text: str) -> str:
    """Remove phone numbers, emails, PIN codes, and obvious street address fragments."""
    cleaned = _EMAIL_RE.sub("[EMAIL]", text)
    cleaned = _PHONE_RE.sub("[PHONE]", cleaned)
    cleaned = _PIN_RE.sub("[PIN]", cleaned)
    cleaned = _ADDRESS_HINT_RE.sub("[ADDRESS]", cleaned)
    return cleaned


def _parse_datetime(date_str: str, time_str: str) -> datetime:
    time_norm = time_str.strip().upper()
    for d_fmt in ("%d/%m/%Y", "%d/%m/%y", "%m/%d/%Y", "%m/%d/%y"):
        for t_fmt in ("%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(f"{date_str} {time_norm}", f"{d_fmt} {t_fmt}").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                continue
    return datetime.now(timezone.utc)


def parse_export_text(content: str, owner_name: str = "") -> list[dict]:
    """Parse Android and iOS WhatsApp .txt exported chat lines with PII redaction."""
    owner_lower = owner_name.strip().lower()
    messages: list[dict] = []
    current: dict | None = None

    for raw_line in content.splitlines():
        line = raw_line.strip("\ufeff\r")
        match = _LINE_ANDROID.match(line) or _LINE_IOS.match(line)
        if match:
            if current is not None:
                messages.append(current)
            date_s, time_s, sender, body = match.groups()
            sender = sender.strip()
            direction = "outbound" if (owner_lower and owner_lower in sender.lower()) else "inbound"
            current = {
                "sent_at": _parse_datetime(date_s, time_s),
                "sender": sender,
                "direction": direction,
                "body": body.strip(),
            }
        elif current is not None and line:
            current["body"] = f"{current['body']}\n{line}".strip()

    if current is not None:
        messages.append(current)

    for m in messages:
        m["body"] = redact_pii(m["body"])
        sig = f"{m['sent_at'].isoformat()}|{m['direction']}|{m['body']}"
        m["wamid"] = "export:" + hashlib.sha256(sig.encode("utf-8")).hexdigest()[:32]
    return messages
