"""YCloud WhatsApp Cloud API client with backoff retries and idempotency checks."""

import asyncio
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class YCloudError(RuntimeError):
    """Raised when YCloud API returns an unrecoverable error."""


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

    async def _post_with_retry(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key:
            if settings.local_demo_mode:
                ext = payload.get("externalId") or "msg"
                logger.info("LOCAL_DEMO_MODE: simulated YCloud send to %s", payload.get("to"))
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
                    resp = await client.post(url, headers=self._headers(), json=payload)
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
                        "YCloud send attempt %d/%d failed (%s); retrying in %ds",
                        attempt,
                        self.max_retries,
                        type(exc).__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)

        raise YCloudError(f"YCloud request failed after {self.max_retries} attempts: {last_exc}")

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
