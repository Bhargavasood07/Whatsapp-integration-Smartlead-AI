import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_owner
from app.db import pool
from app.schemas import KnowledgeCreateRequest, KnowledgeUpdateRequest
from app.services.gemini import gemini_service
from app.services.memory import vector_literal

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/knowledge",
    tags=["knowledge"],
    dependencies=[Depends(require_owner)],
)


async def _try_embed(title: str, content: str) -> str | None:
    try:
        vec = await gemini_service.embed_text(
            f"{title}\n\n{content}", task_type="RETRIEVAL_DOCUMENT"
        )
        return vector_literal(vec)
    except Exception as exc:
        logger.warning("Skipping embedding generation (%s)", type(exc).__name__)
        return None


@router.get("")
async def list_knowledge(approved_only: bool = Query(default=False)) -> dict:
    where = "WHERE approved = TRUE" if approved_only else ""
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT id, title, category, content, approved, version,
                       (embedding IS NOT NULL) AS has_embedding,
                       created_at, updated_at
                FROM knowledge
                {where}
                ORDER BY category, title
                """
            )
            rows = await cur.fetchall()
    return {"items": rows, "count": len(rows)}


@router.post("")
async def create_knowledge(payload: KnowledgeCreateRequest) -> dict:
    vec = await _try_embed(payload.title, payload.content)
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO knowledge (title, category, content, embedding, approved)
                VALUES (%s, %s, %s, %s::vector, %s)
                RETURNING id, title, category, content, approved, version,
                          (embedding IS NOT NULL) AS has_embedding, updated_at
                """,
                (payload.title, payload.category, payload.content, vec, payload.approved),
            )
            row = await cur.fetchone()
        await conn.commit()
    return {"status": "created", "item": row}


@router.put("")
async def update_knowledge(payload: KnowledgeUpdateRequest) -> dict:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, title, category, content, approved, version FROM knowledge WHERE id = %s",
                (str(payload.id),),
            )
            existing = await cur.fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="Knowledge item not found")

            new_title = payload.title if payload.title is not None else existing["title"]
            new_category = (
                payload.category if payload.category is not None else existing["category"]
            )
            new_content = (
                payload.content if payload.content is not None else existing["content"]
            )
            new_approved = (
                payload.approved if payload.approved is not None else existing["approved"]
            )
            text_changed = (
                new_title != existing["title"] or new_content != existing["content"]
            )
            vec = await _try_embed(new_title, new_content) if text_changed else None

            if text_changed and vec is not None:
                await cur.execute(
                    """
                    UPDATE knowledge
                    SET title = %s, category = %s, content = %s, approved = %s,
                        embedding = %s::vector, version = version + 1
                    WHERE id = %s
                    RETURNING id, title, category, content, approved, version,
                              (embedding IS NOT NULL) AS has_embedding, updated_at
                    """,
                    (new_title, new_category, new_content, new_approved, vec, str(payload.id)),
                )
            else:
                await cur.execute(
                    """
                    UPDATE knowledge
                    SET title = %s, category = %s, content = %s, approved = %s,
                        version = CASE WHEN %s THEN version + 1 ELSE version END
                    WHERE id = %s
                    RETURNING id, title, category, content, approved, version,
                              (embedding IS NOT NULL) AS has_embedding, updated_at
                    """,
                    (new_title, new_category, new_content, new_approved, text_changed, str(payload.id)),
                )
            row = await cur.fetchone()
        await conn.commit()
    return {"status": "updated", "item": row}
