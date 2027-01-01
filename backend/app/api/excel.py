"""Owner-only Microsoft Excel Online connection and sync status endpoints."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_owner
from app.db import pool
from app.services.excel_online import (
    complete_device_login, excel_connection_status, start_device_login,
)

router = APIRouter(prefix="/integrations/excel", tags=["Excel Online"], dependencies=[Depends(require_owner)])


class DeviceCodeRequest(BaseModel):
    device_code: str = Field(min_length=10, max_length=4096)


@router.get("/status")
async def status() -> dict:
    return await excel_connection_status()


@router.post("/device-code")
async def device_code() -> dict:
    try:
        data = await start_device_login()
        return {key: data.get(key) for key in ("user_code", "device_code", "verification_uri",
                "verification_uri_complete", "message", "expires_in", "interval")}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/complete-device-login")
async def complete(payload: DeviceCodeRequest) -> dict:
    try:
        return await complete_device_login(payload.device_code)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.post("/sync-pending")
async def sync_pending() -> dict:
    """Queue messages received before Excel authorization or during an outage."""
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO jobs (type, payload)
                   SELECT 'sync_excel_message', jsonb_build_object('message_id', message_id::text)
                   FROM excel_message_sync WHERE status <> 'synced'
                   ORDER BY updated_at ASC LIMIT 500"""
            )
            queued = cur.rowcount
        await conn.commit()
    return {"status": "queued", "count": queued}
