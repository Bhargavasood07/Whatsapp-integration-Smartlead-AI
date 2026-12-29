import hashlib
import hmac
import json
import logging
import time

from fastapi import APIRouter, HTTPException, Request

from app.config import settings
from app.db import pool

logger = logging.getLogger(__name__)
router = APIRouter(tags=["webhooks"])


def parse_signature_header(header: str) -> tuple[str, str]:
    parts: dict[str, str] = {}
    for item in header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.strip()] = v.strip()
    return parts.get("t", ""), parts.get("s", "")


def valid(
    raw: bytes,
    header: str,
    secret: str | None = None,
    tolerance_seconds: int | None = None,
) -> bool:
    """
    Verify YCloud-Signature header (`t=<unix>,s=<hex>`) using HMAC-SHA256 over `t.<raw>`.
    Uses constant-time comparison and optional timestamp freshness check.
    """
    webhook_secret = settings.ycloud_webhook_secret if secret is None else secret
    if not webhook_secret or not header:
        return False

    timestamp, received_sig = parse_signature_header(header)
    if not timestamp or not received_sig:
        return False

    tol = (
        settings.ycloud_signature_tolerance_seconds
        if tolerance_seconds is None
        else tolerance_seconds
    )
    if tol > 0:
        try:
            ts_int = int(timestamp)
        except ValueError:
            return False
        if abs(int(time.time()) - ts_int) > tol:
            return False

    signed = timestamp.encode("utf-8") + b"." + raw
    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        signed,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(received_sig.encode("utf-8"), expected.encode("utf-8"))


@router.post("/webhooks/ycloud")
async def receive(request: Request) -> dict[str, str]:
    raw = await request.body()
    sig_header = request.headers.get("YCloud-Signature", "")
    if not valid(raw, sig_header):
        logger.warning("Rejected webhook with invalid YCloud-Signature")
        raise HTTPException(status_code=401, detail="Invalid signature")

    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    event_id = event.get("id")
    event_type = event.get("type")
    if not event_id or not event_type:
        raise HTTPException(status_code=400, detail="Missing event id or type")

    # Store raw event and enqueue worker job atomically; duplicate event IDs are ignored.
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                WITH new AS (
                    INSERT INTO events (id, type, raw)
                    VALUES (%s, %s, %s::jsonb)
                    ON CONFLICT (id) DO NOTHING
                    RETURNING id
                )
                INSERT INTO jobs (type, payload)
                SELECT 'route_event', jsonb_build_object('event_id', id) FROM new
                """,
                (str(event_id), str(event_type), raw.decode("utf-8")),
            )
        await conn.commit()

    return {"status": "ok"}
