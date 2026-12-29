import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings

security = HTTPBearer(auto_error=False)


def hash_password(password: str, salt: str | None = None) -> str:
    """Generate a PBKDF2-SHA256 salted hash suitable for OWNER_PASSWORD_HASH."""
    salt_hex = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_hex.encode("utf-8"), 120_000
    ).hex()
    return f"pbkdf2_sha256${salt_hex}${digest}"


def verify_password(plain_password: str) -> bool:
    if settings.owner_password_hash:
        parts = settings.owner_password_hash.split("$")
        if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
            return False
        computed = hash_password(plain_password, salt=parts[1])
        return hmac.compare_digest(computed, settings.owner_password_hash)
    if settings.owner_password:
        return hmac.compare_digest(plain_password, settings.owner_password)
    return False


def create_access_token(email: str) -> tuple[str, datetime]:
    expires = datetime.now(timezone.utc) + timedelta(hours=settings.jwt_expire_hours)
    payload = {
        "sub": email,
        "role": "owner",
        "iat": datetime.now(timezone.utc),
        "exp": expires,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return token, expires


def require_owner(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    try:
        payload = jwt.decode(
            credentials.credentials, settings.jwt_secret, algorithms=["HS256"]
        )
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    if payload.get("role") != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )
    return payload
