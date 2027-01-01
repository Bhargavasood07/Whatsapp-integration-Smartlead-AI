from fastapi import APIRouter, Depends

from app.auth import require_owner
from app.db import pool

router = APIRouter(
    prefix="/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_owner)],
)


@router.get("/summary")
async def get_summary() -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    COUNT(*)::int AS total_leads,
                    COUNT(*) FILTER (WHERE score = 'Hot')::int AS hot_leads,
                    COUNT(*) FILTER (WHERE score = 'Warm')::int AS warm_leads,
                    COUNT(*) FILTER (WHERE score = 'Cold')::int AS cold_leads,
                    COUNT(*) FILTER (WHERE score IN ('Warm', 'Cold'))::int AS other_leads,
                    COUNT(*) FILTER (WHERE stage = 'Interested')::int AS stage_interested,
                    COUNT(*) FILTER (WHERE stage = 'Negotiating')::int AS stage_negotiating,
                    COUNT(*) FILTER (WHERE stage = 'Converted')::int AS stage_converted,
                    COUNT(*) FILTER (WHERE stage = 'Lost')::int AS stage_lost,
                    COUNT(*) FILTER (WHERE followup_status IN ('pending', 'overdue') AND stage NOT IN ('Converted', 'Lost'))::int AS followups_due
                FROM leads
                """
            )
            overview = await cur.fetchone()

            await cur.execute(
                """
                SELECT COALESCE(latest_sentiment, 'neutral') AS sentiment, COUNT(*)::int AS count
                FROM leads
                GROUP BY COALESCE(latest_sentiment, 'neutral')
                ORDER BY count DESC
                """
            )
            sentiments = await cur.fetchall()

            await cur.execute(
                """
                SELECT COALESCE(latest_intent, 'other') AS intent, COUNT(*)::int AS count
                FROM leads
                WHERE latest_intent IS NOT NULL
                GROUP BY latest_intent
                ORDER BY count DESC
                LIMIT 10
                """
            )
            intents = await cur.fetchall()

            if pool.dialect == "sqlite":
                await cur.execute("SELECT keywords FROM leads")
                kw_rows = await cur.fetchall()
                counts: dict[str, int] = {}
                for r in kw_rows:
                    for kw in (r.get("keywords") or []):
                        counts[kw] = counts.get(kw, 0) + 1
                keywords = [
                    {"keyword": k, "count": v}
                    for k, v in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:12]
                ]
            else:
                await cur.execute(
                    """
                    SELECT kw AS keyword, COUNT(*)::int AS count
                    FROM leads, unnest(keywords) AS kw
                    GROUP BY kw
                    ORDER BY count DESC, kw ASC
                    LIMIT 12
                    """
                )
                keywords = await cur.fetchall()

            await cur.execute(
                """
                SELECT source, COUNT(*)::int AS count
                FROM leads
                GROUP BY source
                ORDER BY count DESC
                """
            )
            sources = await cur.fetchall()

            await cur.execute(
                """
                SELECT
                    ta.id,
                    c.name AS contact_name,
                    c.phone,
                    ta.intent,
                    ta.sentiment,
                    ta.keywords,
                    ta.lead_score,
                    ta.summary,
                    ta.created_at
                FROM text_analyses ta
                JOIN contacts c ON c.id = ta.contact_id
                ORDER BY ta.created_at DESC
                LIMIT 15
                """
            )
            recent_analyses = await cur.fetchall()

    return {
        "overview": overview or {},
        "sentiments": sentiments,
        "intents": intents,
        "keywords": keywords,
        "sources": sources,
        "recent_analyses": recent_analyses,
    }
