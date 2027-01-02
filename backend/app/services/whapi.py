"""Whapi.Cloud WhatsApp API client (no Meta Business verification required)."""

import asyncio
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class WhapiError(RuntimeError):
    """Raised when Whapi.Cloud API returns an unrecoverable error."""


def normalize_whapi_recipient(to_phone: str) -> str:
    """Format a phone number or JID for Whapi.Cloud (`digits@s.whatsapp.net` or `@g.us`)."""
    raw = str(to_phone or "").strip()
    if not raw:
        return raw
    if "@s.whatsapp.net" in raw or "@g.us" in raw:
        return raw
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 7:
        return f"{digits}@s.whatsapp.net"
    return raw


def extract_phone_from_whapi(raw_jid_or_phone: str | None) -> str:
    """Convert Whapi JID (`919876543210@s.whatsapp.net`) or digits into `+<digits>`."""
    raw = str(raw_jid_or_phone or "").strip()
    if not raw:
        return ""
    local = raw.split("@", 1)[0]
    digits = "".join(ch for ch in local if ch.isdigit())
    if len(digits) >= 7:
        return f"+{digits}"
    return raw


class WhapiClient:
    def __init__(
        self,
        api_token: str | None = None,
        base_url: str | None = None,
        max_retries: int = 3,
    ) -> None:
        self.api_token = (
            settings.whapi_api_token if api_token is None else api_token
        ).strip()
        self.base_url = (
            settings.whapi_base_url if base_url is None else base_url
        ).rstrip("/")
        self.max_retries = max_retries

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        allow_demo_send: bool = False,
    ) -> Any:
        if not self.api_token:
            if allow_demo_send and settings.local_demo_mode:
                ext = (payload or {}).get("externalId") or "whapi"
                logger.info(
                    "LOCAL_DEMO_MODE: simulated Whapi.Cloud send to %s",
                    (payload or {}).get("to"),
                )
                return {
                    "sent": True,
                    "id": f"whapi.demo.{ext}",
                    "wamid": f"whapi.demo.{ext}",
                    "status": "sent",
                    "demo": True,
                }
            raise WhapiError("WHAPI_API_TOKEN is not configured.")

        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None

        async with httpx.AsyncClient(timeout=20.0) as client:
            for attempt in range(1, self.max_retries + 1):
                try:
                    resp = await client.request(
                        method,
                        url,
                        headers=self._headers(),
                        json=payload if method in ("POST", "PATCH", "PUT") else None,
                        params=params,
                    )
                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise WhapiError(f"Transient Whapi HTTP {resp.status_code}")
                    if resp.status_code >= 400:
                        raise httpx.HTTPStatusError(
                            f"Whapi HTTP {resp.status_code}: {resp.text[:300]}",
                            request=resp.request,
                            response=resp,
                        )
                    return resp.json() if resp.content else {}
                except (httpx.TimeoutException, httpx.TransportError, WhapiError) as exc:
                    last_exc = exc
                    if attempt == self.max_retries:
                        break
                    delay = 2 ** (attempt - 1)
                    logger.warning(
                        "Whapi %s %s attempt %d/%d failed (%s); retrying in %ds",
                        method,
                        path,
                        attempt,
                        self.max_retries,
                        type(exc).__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)

        raise WhapiError(f"Whapi request failed after {self.max_retries} attempts: {last_exc}")

    async def get_health(self) -> dict[str, Any]:
        """Check Whapi channel health, status, and connected phone number."""
        data = await self._request_with_retry("GET", "/health", params={"wakeup": "false"})
        return data if isinstance(data, dict) else {}

    async def get_settings(self) -> dict[str, Any]:
        """Retrieve current Whapi channel settings including registered webhooks."""
        data = await self._request_with_retry("GET", "/settings")
        return data if isinstance(data, dict) else {}

    async def list_chats(self, count: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        """Fetch WhatsApp chats list from Whapi.Cloud (`GET /chats`)."""
        data = await self._request_with_retry(
            "GET",
            "/chats",
            params={"count": max(1, min(count, 500)), "offset": max(0, offset)},
        )
        if isinstance(data, list):
            return [c for c in data if isinstance(c, dict)]
        if isinstance(data, dict):
            for key in ("chats", "items", "data"):
                val = data.get(key)
                if isinstance(val, list):
                    return [c for c in val if isinstance(c, dict)]
        return []

    async def list_chat_messages(
        self,
        chat_id: str,
        count: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Fetch messages for a given chat from Whapi.Cloud (`GET /messages/list/{ChatID}`)."""
        target = normalize_whapi_recipient(chat_id)
        if not target:
            return []
        data = await self._request_with_retry(
            "GET",
            f"/messages/list/{target}",
            params={"count": max(1, min(count, 500)), "offset": max(0, offset)},
        )
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        if isinstance(data, dict):
            for key in ("messages", "items", "data"):
                val = data.get(key)
                if isinstance(val, list):
                    return [m for m in val if isinstance(m, dict)]
        return []

    async def register_webhook_endpoint(self, webhook_url: str) -> dict[str, Any]:
        """Register or preserve a POST `messages` webhook on Whapi.Cloud via PATCH /settings."""
        target = webhook_url.strip().rstrip("/")
        current = await self.get_settings()
        existing_hooks = list(current.get("webhooks") or [])

        for hook in existing_hooks:
            if not isinstance(hook, dict):
                continue
            existing_url = str(hook.get("url") or "").strip().rstrip("/")
            events = {
                str(ev.get("type") or "").lower()
                for ev in (hook.get("events") or [])
                if isinstance(ev, dict)
            }
            if existing_url == target and "messages" in events:
                return {"url": webhook_url.strip(), "already_existed": True, "webhooks": existing_hooks}

        updated_hooks = [
            hook
            for hook in existing_hooks
            if isinstance(hook, dict)
            and str(hook.get("url") or "").strip().rstrip("/") != target
        ]
        updated_hooks.append(
            {
                "url": webhook_url.strip(),
                "mode": "post",
                "events": [{"type": "messages", "method": "post"}],
            }
        )
        res = await self._request_with_retry(
            "PATCH",
            "/settings",
            payload={"webhooks": updated_hooks},
        )
        return {
            "url": webhook_url.strip(),
            "already_existed": False,
            "webhooks": (res or {}).get("webhooks", updated_hooks),
        }

    async def mark_as_read(self, message_id: str) -> dict[str, Any]:
        """Mark an incoming WhatsApp message as read via PUT /messages/{id}."""
        if not message_id:
            return {}
        data = await self._request_with_retry("PUT", f"/messages/{message_id}")
        return data if isinstance(data, dict) else {}

    async def send_text(
        self,
        to_phone: str,
        body: str,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        """Send a WhatsApp text message via Whapi.Cloud (`POST /messages/text`)."""
        payload: dict[str, Any] = {
            "to": normalize_whapi_recipient(to_phone),
            "body": body,
        }
        res = await self._request_with_retry(
            "POST",
            "/messages/text",
            payload=payload,
            allow_demo_send=True,
        )
        if not isinstance(res, dict):
            return {"id": external_id or "whapi.sent", "wamid": external_id or "whapi.sent", "status": "sent"}

        msg_obj = res.get("message") if isinstance(res.get("message"), dict) else {}
        msg_id = str(
            res.get("wamid")
            or res.get("id")
            or msg_obj.get("id")
            or external_id
            or "whapi.sent"
        )
        return {**res, "id": msg_id, "wamid": msg_id}

    async def send_template(
        self,
        to_phone: str,
        template_name: str,
        language_code: str = "en",
        components: list[dict[str, Any]] | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        """Whapi.Cloud sends normal messages without Meta template gating; extract body text."""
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


def get_whatsapp_client():
    """Return configured WhatsApp client (`OpenWAClient`, `WhapiClient`, or `YCloudClient`)."""
    from app.services.openwa import OpenWAClient
    from app.services.ycloud import YCloudClient

    pref = (settings.whatsapp_provider or "auto").strip().lower()
    if pref == "openwa":
        return OpenWAClient()
    if pref == "whapi":
        return WhapiClient()
    if pref == "ycloud":
        return YCloudClient()
    if settings.openwa_api_key.strip():
        return OpenWAClient()
    if settings.whapi_api_token.strip():
        return WhapiClient()
    return YCloudClient()
