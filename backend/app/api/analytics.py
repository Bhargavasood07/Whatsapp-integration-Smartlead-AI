from fastapi import APIRouter, Depends

from app.auth import require_owner
from app.db import pool
from app.services.workspaces import current_workspace_email

router = APIRouter(
    prefix="/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_owner)],
)


@router.get("/summary")
async def get_summary() -> dict:
    ws = current_workspace_email()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    COUNT(*)::int AS total_leads,
                    COUNT(*) FILTER (WHERE l.score = 'Hot')::int AS hot_leads,
                    COUNT(*) FILTER (WHERE l.score = 'Warm')::int AS warm_leads,
                    COUNT(*) FILTER (WHERE l.score = 'Cold')::int AS cold_leads,
                    COUNT(*) FILTER (WHERE l.score IN ('Warm', 'Cold'))::int AS other_leads,
                    COUNT(*) FILTER (WHERE l.stage = 'Interested')::int AS stage_interested,
                    COUNT(*) FILTER (WHERE l.stage = 'Negotiating')::int AS stage_negotiating,
                    COUNT(*) FILTER (WHERE l.stage = 'Converted')::int AS stage_converted,
                    COUNT(*) FILTER (WHERE l.stage = 'Lost')::int AS stage_lost,
                    COUNT(*) FILTER (WHERE l.followup_status IN ('pending', 'overdue') AND l.stage NOT IN ('Converted', 'Lost'))::int AS followups_due
                FROM leads l
                JOIN contacts c ON c.id = l.contact_id
                WHERE c.workspace_email = %s
                """,
                (ws,),
            )
            overview = await cur.fetchone()

            await cur.execute(
                """
                SELECT COALESCE(l.latest_sentiment, 'neutral') AS sentiment, COUNT(*)::int AS count
                FROM leads l
                JOIN contacts c ON c.id = l.contact_id
                WHERE c.workspace_email = %s
                GROUP BY COALESCE(l.latest_sentiment, 'neutral')
                ORDER BY count DESC
                """,
                (ws,),
            )
            sentiments = await cur.fetchall()

            await cur.execute(
                """
                SELECT COALESCE(l.latest_intent, 'other') AS intent, COUNT(*)::int AS count
                FROM leads l
                JOIN contacts c ON c.id = l.contact_id
                WHERE c.workspace_email = %s AND l.latest_intent IS NOT NULL
                GROUP BY l.latest_intent
                ORDER BY count DESC
                LIMIT 10
                """,
                (ws,),
            )
            intents = await cur.fetchall()

            if pool.dialect == "sqlite":
                await cur.execute(
                    "SELECT l.keywords FROM leads l JOIN contacts c ON c.id = l.contact_id WHERE c.workspace_email = %s",
                    (ws,),
                )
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
                    FROM leads l
                    JOIN contacts c ON c.id = l.contact_id, unnest(l.keywords) AS kw
                    WHERE c.workspace_email = %s
                    GROUP BY kw
                    ORDER BY count DESC, kw ASC
                    LIMIT 12
                    """,
                    (ws,),
                )
                keywords = await cur.fetchall()

            await cur.execute(
                """
                SELECT l.source, COUNT(*)::int AS count
                FROM leads l
                JOIN contacts c ON c.id = l.contact_id
                WHERE c.workspace_email = %s
                GROUP BY l.source
                ORDER BY count DESC
                """,
                (ws,),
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
                WHERE c.workspace_email = %s
                ORDER BY ta.created_at DESC
                LIMIT 15
                """,
                (ws,),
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
