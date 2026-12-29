"""Loads knowledge_base/*.md sections into Supabase knowledge table with 768-dim Gemini embeddings.

Usage:
  python scripts/seed_knowledge.py           # loads as approved=FALSE (safe default)
  python scripts/seed_knowledge.py --approve # marks entries approved=TRUE after owner review
"""

import argparse
import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import psycopg  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.gemini import gemini_service  # noqa: E402
from app.services.memory import vector_literal  # noqa: E402

CATEGORY_MAP = {
    "faq": "faq",
    "pricing_policy": "pricing",
    "escalation_policy": "escalation",
}


def parse_markdown_sections(path: Path) -> list[tuple[str, str, str]]:
    category = CATEGORY_MAP.get(path.stem, "faq")
    text = path.read_text(encoding="utf-8")
    sections = re.split(r"(?m)^##\s+", text)
    results: list[tuple[str, str, str]] = []
    for sec in sections[1:]:
        lines = sec.strip().splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        body = "\n".join(lines[1:]).strip()
        if body:
            results.append((title, category, body))
    return results


async def run(approve: bool) -> None:
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is not configured in .env")

    kb_dir = ROOT / "knowledge_base"
    entries: list[tuple[str, str, str]] = []
    for md in sorted(kb_dir.glob("*.md")):
        entries.extend(parse_markdown_sections(md))

    print(f"Found {len(entries)} sections across knowledge_base/*.md")
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        async with conn.cursor() as cur:
            for title, category, content in entries:
                has_placeholder = "[FILL IN]" in content
                is_approved = approve and not has_placeholder
                if approve and has_placeholder:
                    print(f"  [SKIP APPROVAL - contains FILL IN] {title}")
                vec_sql = None
                if settings.gemini_api_key:
                    vec = await gemini_service.embed_text(
                        f"{title}\n\n{content}", task_type="RETRIEVAL_DOCUMENT"
                    )
                    vec_sql = vector_literal(vec)
                await cur.execute(
                    """
                    INSERT INTO knowledge (title, category, content, embedding, approved)
                    VALUES (%s, %s, %s, %s::vector, %s)
                    ON CONFLICT (title) DO UPDATE SET
                        category = EXCLUDED.category,
                        content = EXCLUDED.content,
                        embedding = COALESCE(EXCLUDED.embedding, knowledge.embedding),
                        approved = EXCLUDED.approved,
                        version = knowledge.version + 1,
                        updated_at = NOW()
                    """,
                    (title, category, content, vec_sql, is_approved),
                )
                print(f"  Upserted: {title} (approved={is_approved}, embedded={vec_sql is not None})")
        await conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--approve", action="store_true", help="Approve entries without [FILL IN]")
    args = parser.parse_args()
    asyncio.run(run(args.approve))


if __name__ == "__main__":
    main()
