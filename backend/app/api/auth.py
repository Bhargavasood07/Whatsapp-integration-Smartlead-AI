import hmac

from fastapi import APIRouter, HTTPException, status

from app.auth import create_access_token, verify_password
from app.config import settings
from app.schemas import LoginRequest, LoginResponse

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
async def login(payload: LoginRequest) -> LoginResponse:
    email_ok = hmac.compare_digest(
        payload.email.strip().lower(), settings.owner_email.strip().lower()
    )
    if not email_ok or not verify_password(payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    token, expires_at = create_access_token(settings.owner_email)
    return LoginResponse(access_token=token, expires_at=expires_at)
