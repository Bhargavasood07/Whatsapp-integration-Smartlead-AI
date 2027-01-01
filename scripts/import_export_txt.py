"""WhatsApp Business .txt chat export CLI importer with PII redaction."""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import psycopg  # noqa: E402

from app.services.export_parser import parse_export_text, redact_pii  # noqa: E402, F401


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
