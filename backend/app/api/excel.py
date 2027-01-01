"""Owner-only Microsoft Excel Online connection and sync status endpoints."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_owner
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
