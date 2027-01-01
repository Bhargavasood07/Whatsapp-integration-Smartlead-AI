"""YCloud WhatsApp Cloud API client with backoff retries and idempotency checks."""

import asyncio
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


REQUIRED_COEXISTENCE_EVENTS: tuple[str, ...] = (
    "whatsapp.inbound_message.received",
    "whatsapp.smb.history",
    "whatsapp.smb.message.echoes",
    "whatsapp.smb.app.state.sync",
    "whatsapp.message.updated",
)


class YCloudError(RuntimeError):
    """Raised when YCloud API returns an unrecoverable error."""


def _extract_list_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("items", "data"):
            val = data.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


class YCloudClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        business_number: str | None = None,
        max_retries: int = 3,
    ) -> None:
        self.api_key = settings.ycloud_api_key if api_key is None else api_key
        self.base_url = (settings.ycloud_base_url if base_url is None else base_url).rstrip("/")
        self.business_number = (
            settings.wa_business_number if business_number is None else business_number
        )
        self.max_retries = max_retries

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        }

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        allow_demo_send: bool = False,
    ) -> Any:
        if not self.api_key:
            if allow_demo_send and settings.local_demo_mode:
                ext = (payload or {}).get("externalId") or "msg"
                logger.info("LOCAL_DEMO_MODE: simulated YCloud send to %s", (payload or {}).get("to"))
                return {
                    "id": f"demo:{ext}",
                    "wamid": f"wamid.demo.{ext}",
                    "status": "sent",
                    "demo": True,
                }
            raise YCloudError("YCLOUD_API_KEY is not configured.")
        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None

        async with httpx.AsyncClient(timeout=20.0) as client:
            for attempt in range(1, self.max_retries + 1):
                try:
                    resp = await client.request(
                        method,
                        url,
                        headers=self._headers(),
                        json=payload if method != "GET" else None,
                        params=params,
                    )
                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise YCloudError(f"Transient YCloud HTTP {resp.status_code}")
                    if resp.status_code >= 400:
                        raise httpx.HTTPStatusError(
                            f"YCloud HTTP {resp.status_code}: {resp.text[:300]}",
                            request=resp.request,
                            response=resp,
                        )
                    return resp.json()
                except (httpx.TimeoutException, httpx.TransportError, YCloudError) as exc:
                    last_exc = exc
                    if attempt == self.max_retries:
                        break
                    delay = 2 ** (attempt - 1)
                    logger.warning(
                        "YCloud %s %s attempt %d/%d failed (%s); retrying in %ds",
                        method,
                        path,
                        attempt,
                        self.max_retries,
                        type(exc).__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)

        raise YCloudError(f"YCloud request failed after {self.max_retries} attempts: {last_exc}")

    async def _post_with_retry(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request_with_retry(
            "POST", path, payload=payload, allow_demo_send=True
        )

    async def list_phone_numbers(self) -> list[dict[str, Any]]:
        """Retrieve connected WhatsApp Business phone numbers from YCloud v2 API."""
        data = await self._request_with_retry("GET", "/whatsapp/phoneNumbers", params={"limit": 20})
        return _extract_list_items(data)

    async def list_webhook_endpoints(self) -> list[dict[str, Any]]:
        """List registered webhook endpoints on YCloud."""
        data = await self._request_with_retry("GET", "/webhookEndpoints", params={"limit": 50})
        return _extract_list_items(data)

    async def register_webhook_endpoint(
        self,
        webhook_url: str,
        description: str = "WA-SmartLead AI Official Coexistence Agent",
    ) -> dict[str, Any]:
        """Find matching coexistence webhook endpoint or register a new one on YCloud."""
        normalized_target = webhook_url.strip().rstrip("/")
        required = list(REQUIRED_COEXISTENCE_EVENTS)

        for existing in await self.list_webhook_endpoints():
            existing_url = str(existing.get("url") or "").strip().rstrip("/")
            events = set(existing.get("enabledEvents") or [])
            if existing_url == normalized_target and set(required).issubset(events):
                return {**existing, "already_existed": True}

        created = await self._request_with_retry(
            "POST",
            "/webhookEndpoints",
            payload={
                "url": webhook_url.strip(),
                "enabledEvents": required,
                "description": description,
            },
        )
        return {**(created if isinstance(created, dict) else {}), "already_existed": False}

    async def send_text(
        self,
        to_phone: str,
        body: str,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        """Send a free-form WhatsApp text reply (valid inside 24h customer service window)."""
        payload: dict[str, Any] = {
            "from": self.business_number,
            "to": to_phone,
            "type": "text",
            "text": {"body": body},
        }
        if external_id:
            payload["externalId"] = external_id
        return await self._post_with_retry("/whatsapp/messages/sendDirectly", payload)

    async def send_template(
        self,
        to_phone: str,
        template_name: str,
        language_code: str = "en",
        components: list[dict[str, Any]] | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        """Send an approved WhatsApp template message (required outside 24h window)."""
        template: dict[str, Any] = {
            "name": template_name,
            "language": {"code": language_code},
        }
        if components:
            template["components"] = components
        payload: dict[str, Any] = {
            "from": self.business_number,
            "to": to_phone,
            "type": "template",
            "template": template,
        }
        if external_id:
            payload["externalId"] = external_id
        return await self._post_with_retry("/whatsapp/messages/sendDirectly", payload)
