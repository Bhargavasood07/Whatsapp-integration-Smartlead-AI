import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import _DEFAULT_OWNER_PASSWORD_HASH, settings

logger = logging.getLogger(__name__)
security = HTTPBearer(auto_error=False)


def hash_password(password: str, salt: str | None = None) -> str:
    """Generate a PBKDF2-SHA256 salted hash suitable for OWNER_PASSWORD_HASH."""
    salt_hex = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_hex.encode("utf-8"), 120_000
    ).hex()
    return f"pbkdf2_sha256${salt_hex}${digest}"


def verify_password_against_hash(plain_password: str, stored_hash: str) -> bool:
    parts = (stored_hash or "").split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    computed = hash_password(plain_password, salt=parts[1])
    return hmac.compare_digest(computed, stored_hash)


def verify_password(plain_password: str) -> bool:
    if settings.owner_password and (
        not settings.owner_password_hash
        or settings.owner_password_hash == _DEFAULT_OWNER_PASSWORD_HASH
    ):
        return hmac.compare_digest(plain_password, settings.owner_password)
    if settings.owner_password_hash:
        return verify_password_against_hash(plain_password, settings.owner_password_hash)
    if settings.owner_password:
        return hmac.compare_digest(plain_password, settings.owner_password)
    return False


def create_access_token(email: str, role: str = "owner") -> tuple[str, datetime]:
    expires = datetime.now(timezone.utc) + timedelta(hours=settings.jwt_expire_hours)
    payload = {
        "sub": email.strip().lower(),
        "role": role,
        "iat": datetime.now(timezone.utc),
        "exp": expires,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return token, expires


def _decode_local_token(token: str) -> dict | None:
    """Validate the app's existing owner JWT."""
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def _decode_supabase_token(token: str) -> dict | None:
    """Validate a Supabase Auth access token using the project's remote JWKS."""
    if not settings.supabase_auth_enabled:
        return None

    issuer = f"{settings.supabase_url.rstrip('/')}/auth/v1"
    try:
        jwks_client = jwt.PyJWKClient(settings.supabase_jwks_url)
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256", "RS256"],
            audience="authenticated",
            issuer=issuer,
            options={"require": ["exp", "iat", "sub"]},
        )
    except Exception as exc:
        logger.debug("Supabase access-token validation failed (%s).", type(exc).__name__)
        return None


def authenticate_owner_token(token: str) -> dict:
    """Accept the local owner JWT or a Supabase Auth token for OWNER_EMAIL."""
    local_payload = _decode_local_token(token)
    if local_payload is not None:
        if local_payload.get("role") not in ("owner", "user"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return local_payload

    supabase_payload = _decode_supabase_token(token)
    if supabase_payload is not None:
        token_email = str(supabase_payload.get("email") or "").strip().casefold()
        owner_email = settings.owner_email.strip().casefold()
        if not owner_email or not token_email or token_email != owner_email:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Supabase user is not the configured owner",
            )
        return {**supabase_payload, "role": "owner", "auth_provider": "supabase"}

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
    )


def require_owner(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return authenticate_owner_token(credentials.credentials)
