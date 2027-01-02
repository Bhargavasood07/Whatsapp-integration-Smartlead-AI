"""OpenWA (rmyndharis/OpenWA) self-hosted WhatsApp API Gateway client."""

import asyncio
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class OpenWAError(RuntimeError):
    """Raised when OpenWA returns an unrecoverable error."""


def normalize_openwa_chat_id(to_phone: str) -> str:
    """Format a phone number or JID for OpenWA (`<digits>@c.us`, `@g.us`, or `@lid`)."""
    raw = str(to_phone or "").strip()
    if not raw:
        return raw
    if raw.endswith("@s.whatsapp.net"):
        raw = raw.split("@", 1)[0] + "@c.us"
    if "@c.us" in raw or "@g.us" in raw or "@lid" in raw:
        return raw
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 7:
        return f"{digits}@c.us"
    return raw


def extract_phone_from_openwa(raw_jid: str | None, sender_phone: str | None = None) -> str:
    """Convert OpenWA JID (`9198...@c.us` or `@lid` with `senderPhone`) into `+<digits>`."""
    sp_digits = "".join(ch for ch in str(sender_phone or "") if ch.isdigit())
    if len(sp_digits) >= 7:
        return f"+{sp_digits}"
    raw = str(raw_jid or "").strip()
    if not raw:
        return ""
    if raw.endswith("@lid"):
        return raw
    local = raw.split("@", 1)[0]
    digits = "".join(ch for ch in local if ch.isdigit())
    if len(digits) >= 7:
        return f"+{digits}"
    return raw


class OpenWAClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        session_id: str | None = None,
        max_retries: int = 3,
    ) -> None:
        from app.services.workspaces import workspace_setting

        self.api_key = str((workspace_setting("openwa_api_key", settings.openwa_api_key) if api_key is None else api_key) or "").strip()
        self.base_url = str((workspace_setting("openwa_base_url", settings.openwa_base_url) if base_url is None else base_url) or settings.openwa_base_url).rstrip("/")
        self.session_id = str((workspace_setting("openwa_session_id", settings.openwa_session_id) if session_id is None else session_id) or "").strip()
        self.max_retries = max_retries

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if extra:
            hdrs.update(extra)
        return hdrs

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        allow_demo_send: bool = False,
        require_auth: bool = True,
    ) -> Any:
        if require_auth and not self.api_key:
            if allow_demo_send and settings.local_demo_mode:
                ext = (extra_headers or {}).get("Idempotency-Key") or "openwa"
                logger.info(
                    "LOCAL_DEMO_MODE: simulated OpenWA send to %s",
                    (payload or {}).get("chatId"),
                )
                return {
                    "id": f"openwa.demo.{ext}",
                    "wamid": f"openwa.demo.{ext}",
                    "status": "sent",
                    "demo": True,
                }
            raise OpenWAError("OPENWA_API_KEY is not configured.")

        url = f"{self.base_url}/api{path}" if not path.startswith("/api") else f"{self.base_url}{path}"
        last_exc: Exception | None = None

        async with httpx.AsyncClient(timeout=25.0) as client:
            for attempt in range(1, self.max_retries + 1):
                try:
                    resp = await client.request(
                        method,
                        url,
                        headers=self._headers(extra_headers),
                        json=payload if method in ("POST", "PUT", "PATCH") else None,
                        params=params,
                    )
                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise OpenWAError(f"Transient OpenWA HTTP {resp.status_code}")
                    if resp.status_code >= 400:
                        raise httpx.HTTPStatusError(
                            f"OpenWA HTTP {resp.status_code}: {resp.text[:300]}",
                            request=resp.request,
                            response=resp,
                        )
                    return resp.json() if resp.content else {}
                except (httpx.TimeoutException, httpx.TransportError, OpenWAError) as exc:
                    last_exc = exc
                    if attempt == self.max_retries:
                        break
                    delay = 2 ** (attempt - 1)
                    logger.warning(
                        "OpenWA %s %s attempt %d/%d failed (%s); retrying in %ds",
                        method,
                        path,
                        attempt,
                        self.max_retries,
                        type(exc).__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)

        raise OpenWAError(f"OpenWA request failed after {self.max_retries} attempts: {last_exc}")

    async def get_health(self) -> dict[str, Any]:
        data = await self._request_with_retry("GET", "/health/ready", require_auth=False)
        return data if isinstance(data, dict) else {}

    async def list_sessions(self) -> list[dict[str, Any]]:
        data = await self._request_with_retry("GET", "/sessions")
        if isinstance(data, list):
            return [s for s in data if isinstance(s, dict)]
        if isinstance(data, dict) and isinstance(data.get("sessions"), list):
            return [s for s in data["sessions"] if isinstance(s, dict)]
        return []

    async def create_session(self, name: str = "smartlead") -> dict[str, Any]:
        data = await self._request_with_retry("POST", "/sessions", payload={"name": name})
        return data if isinstance(data, dict) else {}

    async def get_session(self, session_id: str) -> dict[str, Any]:
        data = await self._request_with_retry("GET", f"/sessions/{session_id}")
        return data if isinstance(data, dict) else {}

    async def start_session(self, session_id: str) -> dict[str, Any]:
        data = await self._request_with_retry("POST", f"/sessions/{session_id}/start")
        return data if isinstance(data, dict) else {}

    async def get_qr(self, session_id: str) -> dict[str, Any]:
        data = await self._request_with_retry("GET", f"/sessions/{session_id}/qr")
        return data if isinstance(data, dict) else {}

    async def request_pairing_code(self, session_id: str, phone_number: str) -> dict[str, Any]:
        digits = "".join(ch for ch in phone_number if ch.isdigit())
        data = await self._request_with_retry(
            "POST",
            f"/sessions/{session_id}/pairing-code",
            payload={"phoneNumber": digits},
        )
        return data if isinstance(data, dict) else {}

    async def list_webhooks(self, session_id: str) -> list[dict[str, Any]]:
        data = await self._request_with_retry("GET", f"/sessions/{session_id}/webhooks")
        if isinstance(data, list):
            return [w for w in data if isinstance(w, dict)]
        return []

    async def register_webhook_endpoint(
        self,
        session_id: str,
        webhook_url: str,
        secret: str | None = None,
        events: list[str] | None = None,
    ) -> dict[str, Any]:
        target = webhook_url.strip().rstrip("/")
        required = events or ["message.received", "message.sent", "session.status"]
        for existing in await self.list_webhooks(session_id):
            ex_url = str(existing.get("url") or "").strip().rstrip("/")
            ex_events = set(existing.get("events") or [])
            if ex_url == target and existing.get("active", True) and set(required).issubset(ex_events):
                return {**existing, "already_existed": True}

        body: dict[str, Any] = {
            "url": webhook_url.strip(),
            "events": required,
        }
        clean_secret = (secret or "").strip()
        if len(clean_secret) >= 16:
            body["secret"] = clean_secret
        created = await self._request_with_retry(
            "POST",
            f"/sessions/{session_id}/webhooks",
            payload=body,
        )
        return {**(created if isinstance(created, dict) else {}), "already_existed": False}

    async def list_chats(self, session_id: str, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        data = await self._request_with_retry(
            "GET",
            f"/sessions/{session_id}/chats",
            params={"limit": max(1, min(limit, 1000)), "offset": max(0, offset)},
        )
        if isinstance(data, list):
            return [c for c in data if isinstance(c, dict)]
        return []

    async def list_messages(
        self,
        session_id: str,
        chat_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": max(1, min(limit, 100))}
        if chat_id:
            params["chatId"] = normalize_openwa_chat_id(chat_id)
        data = await self._request_with_retry("GET", f"/sessions/{session_id}/messages", params=params)
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            return [m for m in data["messages"] if isinstance(m, dict)]
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        return []

    async def get_chat_history(
        self,
        session_id: str,
        chat_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        target = normalize_openwa_chat_id(chat_id)
        data = await self._request_with_retry(
            "GET",
            f"/sessions/{session_id}/messages/{target}/history",
            params={"limit": max(1, min(limit, 100))},
        )
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        return []

    async def resolve_session_id(self) -> str:
        if self.session_id:
            return self.session_id
        sessions = await self.list_sessions()
        for s in sessions:
            if s.get("status") == "ready":
                self.session_id = str(s["id"])
                return self.session_id
        if sessions:
            self.session_id = str(sessions[0]["id"])
            return self.session_id
        raise OpenWAError("No OpenWA sessions exist yet.")

    async def send_text(
        self,
        to_phone: str,
        body: str,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.api_key and settings.local_demo_mode:
            ext = external_id or "openwa"
            return {
                "id": f"openwa.demo.{ext}",
                "wamid": f"openwa.demo.{ext}",
                "status": "sent",
                "demo": True,
            }
        sid = await self.resolve_session_id()
        extra = {"Idempotency-Key": external_id} if external_id else None
        res = await self._request_with_retry(
            "POST",
            f"/sessions/{sid}/messages/send-text",
            payload={"chatId": normalize_openwa_chat_id(to_phone), "text": body},
            extra_headers=extra,
            allow_demo_send=True,
        )
        if not isinstance(res, dict):
            return {"id": external_id or "openwa.sent", "wamid": external_id or "openwa.sent", "status": "sent"}
        msg_id = str(res.get("id") or res.get("waMessageId") or external_id or "openwa.sent")
        return {**res, "id": msg_id, "wamid": msg_id}

    async def send_template(
        self,
        to_phone: str,
        template_name: str,
        language_code: str = "en",
        components: list[dict[str, Any]] | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        body_text = ""
        for comp in components or []:
            for param in comp.get("parameters") or []:
                txt = str(param.get("text") or "").strip()
                if txt:
                    body_text = txt
                    break
            if body_text:
                break
        if not body_text:
            body_text = f"[{template_name}]"
        return await self.send_text(to_phone=to_phone, body=body_text, external_id=external_id)
