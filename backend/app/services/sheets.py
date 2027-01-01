"""Google Sheets CRM sync helper & n8n webhook notification service."""

import asyncio
import logging
from pathlib import Path
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

SHEET_HEADERS = [
    "Lead ID",
    "Phone",
    "Name",
    "Score",
    "Stage",
    "Product Interest",
    "Quantity",
    "Target Date",
    "Opted Out",
    "Next Follow-up",
    "Notes",
    "Updated At",
]


def format_lead_row(lead: dict[str, Any]) -> list[str]:
    return [
        str(lead.get("id", "")),
        str(lead.get("phone", "")),
        str(lead.get("name") or ""),
        str(lead.get("score", "Cold")),
        str(lead.get("stage", "New")),
        str(lead.get("product_interest") or ""),
        str(lead.get("quantity") or ""),
        str(lead.get("target_date") or ""),
        str(bool(lead.get("opted_out", False))),
        str(lead.get("next_followup_at") or ""),
        str(lead.get("notes") or ""),
        str(lead.get("updated_at") or ""),
    ]


def sync_leads_to_sheet_sync(leads: list[dict[str, Any]]) -> int:
    """Writes lead rows to Google Sheets using a service account (returns row count)."""
    if not settings.google_sheet_id:
        logger.info("GOOGLE_SHEET_ID not configured; skipping direct Sheets sync.")
        return 0
    cred_path = Path(settings.google_service_account_file)
    if not cred_path.exists():
        logger.warning("Service account file not found at %s; skipping Sheets sync.", cred_path)
        return 0

    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(
        str(cred_path),
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    tab = settings.google_sheet_tab
    values = [SHEET_HEADERS] + [format_lead_row(lead) for lead in leads]
    service.spreadsheets().values().update(
        spreadsheetId=settings.google_sheet_id,
        range=f"{tab}!A1",
        valueInputOption="USER_ENTERED",
        body={"values": values},
    ).execute()
    return len(leads)


async def sync_leads_to_sheet(leads: list[dict[str, Any]]) -> int:
    return await asyncio.to_thread(sync_leads_to_sheet_sync, leads)


async def notify_n8n(webhook_path: str, payload: dict[str, Any]) -> bool:
    """Fire-and-forget safe alert/notification to self-hosted n8n webhook."""
    if not settings.n8n_base_url:
        logger.debug("N8N_BASE_URL not configured; skipping webhook %s", webhook_path)
        return False
    url = f"{settings.n8n_base_url.rstrip('/')}/{webhook_path.lstrip('/')}"
    headers = {"Content-Type": "application/json"}
    if settings.n8n_webhook_secret:
        headers["X-N8N-Secret"] = settings.n8n_webhook_secret
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                logger.warning("n8n webhook %s returned HTTP %s", webhook_path, resp.status_code)
                return False
            return True
    except Exception as exc:
        logger.warning("Failed to notify n8n (%s): %s", webhook_path, type(exc).__name__)
        return False
