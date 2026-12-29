"""WhatsApp Business .txt chat export parser with PII redaction.

Usage:
  # Dry run (inspect redacted output, never touches DB)
  python scripts/import_export_txt.py --file data/chat.txt --contact-phone +919999999999 --owner-name "O-Mission Crafting" --dry-run

  # Load into Supabase Postgres (source='export', never triggers AI replies)
  python scripts/import_export_txt.py --file data/chat.txt --contact-phone +919999999999 --owner-name "O-Mission Crafting"
"""

import argparse
import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import psycopg

# Supports both Android ("12/12/2025, 10:15 am - Name: text") and iOS ("[12/12/25, 10:15:30 AM] Name: text")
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
    """Parse WhatsApp exported chat lines (preserving multiline messages)."""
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


def import_file(path: Path, contact_phone: str, owner_name: str, dry_run: bool = False) -> int:
    text = path.read_text(encoding="utf-8", errors="replace")
    parsed = parse_export_text(text, owner_name=owner_name)
    if dry_run:
        print(f"Parsed {len(parsed)} messages (dry run; PII redacted):")
        for m in parsed[:5]:
            print(f"  [{m['sent_at'].isoformat()}] {m['direction']}: {m['body'][:120]}")
        return len(parsed)

    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL must be set to import messages.")

    inserted = 0
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO contacts (phone) VALUES (%s)
                ON CONFLICT (phone) DO UPDATE SET updated_at = NOW()
                RETURNING id
                """,
                (contact_phone,),
            )
            contact_id = cur.fetchone()[0]
            for m in parsed:
                if m["body"] in ("<Media omitted>", "image omitted", "video omitted"):
                    continue
                cur.execute(
                    """
                    INSERT INTO messages (wamid, contact_id, direction, source, body, raw_type, sent_at)
                    VALUES (%s, %s, %s, 'export', %s, 'text', %s)
                    ON CONFLICT (wamid) DO NOTHING
                    """,
                    (m["wamid"], contact_id, m["direction"], m["body"], m["sent_at"]),
                )
                if cur.rowcount:
                    inserted += 1
        conn.commit()
    print(f"Imported {inserted}/{len(parsed)} messages into Supabase (source='export').")
    return inserted


def main() -> None:
    parser = argparse.ArgumentParser(description="Import WhatsApp .txt export with PII redaction")
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--contact-phone", required=True)
    parser.add_argument("--owner-name", default="O-Mission Crafting")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    import_file(args.file, args.contact_phone, args.owner_name, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
