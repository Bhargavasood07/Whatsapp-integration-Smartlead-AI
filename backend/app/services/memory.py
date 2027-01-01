"""Retrieval & customer memory service backed by Supabase pgvector."""

import json
from typing import Any
from uuid import UUID

from app.db import pool
from app.db_sqlite import cosine_similarity
from app.schemas import GeminiAnalysis


def vector_literal(values: list[float]) -> str:
    """Formats a Python float list as a pgvector literal string '[0.1,0.2,...]'."""
    return "[" + ",".join(f"{v:.8f}" for v in values) + "]"


async def retrieve_approved_facts(
    conn: Any,
    query_embedding: list[float],
    match_count: int = 5,
    min_similarity: float = 0.45,
) -> list[dict[str, Any]]:
    if pool.dialect == "sqlite":
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, title, category, content, embedding FROM knowledge WHERE approved = 1"
            )
            rows = await cur.fetchall()
        scored = []
        for r in rows:
            emb_raw = r.get("embedding")
            if not emb_raw:
                continue
            try:
                emb = json.loads(emb_raw) if isinstance(emb_raw, str) else list(emb_raw)
                sim = cosine_similarity(query_embedding, emb)
                if sim >= min_similarity:
                    scored.append({**r, "similarity": sim})
            except Exception:
                continue
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return scored[:match_count]

    vec = vector_literal(query_embedding)
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT id, title, category, content, similarity
            FROM match_knowledge(%s::vector, %s, %s)
            """,
            (vec, match_count, min_similarity),
        )
        return await cur.fetchall()


async def get_recent_messages(
    conn: Any,
    contact_id: UUID | str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT id, direction, source, body, sent_at
            FROM messages
            WHERE contact_id = %s
            ORDER BY sent_at DESC
            LIMIT %s
            """,
            (str(contact_id), limit),
        )
        rows = await cur.fetchall()
    # Return chronologically oldest -> newest for LLM prompt clarity
    return list(reversed(rows))


async def get_style_examples(conn: Any, limit: int = 5) -> list[dict[str, Any]]:
    """Fetch recent owner replies (echo/live outbound) purely for tone guidance."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT body
            FROM messages
            WHERE direction = 'outbound'
              AND source IN ('echo', 'history')
              AND length(body) BETWEEN 15 AND 400
            ORDER BY sent_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        return await cur.fetchall()


async def get_customer_memory(conn: Any, contact_id: UUID | str) -> dict[str, Any] | None:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT summary, budget, requirement, objections, updated_at
            FROM customer_memory
            WHERE contact_id = %s
            """,
            (str(contact_id),),
        )
        return await cur.fetchone()


async def upsert_customer_memory(
    conn: Any,
    contact_id: UUID | str,
    analysis: GeminiAnalysis,
) -> None:
    ld = analysis.lead_details
    if not any([ld.summary, ld.budget, ld.product_interest, ld.objections]):
        return
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO customer_memory (contact_id, summary, budget, requirement, objections)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (contact_id) DO UPDATE SET
                summary = CASE WHEN EXCLUDED.summary <> '' THEN EXCLUDED.summary ELSE customer_memory.summary END,
                budget = COALESCE(EXCLUDED.budget, customer_memory.budget),
                requirement = COALESCE(EXCLUDED.requirement, customer_memory.requirement),
                objections = COALESCE(EXCLUDED.objections, customer_memory.objections),
                updated_at = NOW()
            """,
            (
                str(contact_id),
                ld.summary,
                ld.budget,
                ld.product_interest,
                ld.objections,
            ),
        )
