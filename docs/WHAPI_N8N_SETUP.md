# Whapi.Cloud + n8n WhatsApp Lead Automation Setup

This automation integrates patterns from the four referenced GitHub repositories directly into **WA-SmartLead AI** (`Whatsapp-integration-Smartlead-AI`) and your local **n8n** Docker container (`http://localhost:5678`):

- **`Whapi-Cloud/whatsapp-n8n-bot`** — Whapi.Cloud `messages[]` webhook format (no Meta Business verification required), `@g.us` group filtering, `from_me` echo handling, mark-as-read (`PUT /messages/{id}`), and `POST https://gate.whapi.cloud/messages/text`.
- **`enescingoz/awesome-n8n-templates`** (`LeadBot 24h` & `Qualify WhatsApp Leads`) — AI / rule-based `Hot` / `Warm` / `Cold` lead scoring, Hot-lead owner alerts, and CRM logging.
- **`achiya-automation/whatsapp-n8n-starter`** — Modular webhook entrypoints and safe keyword/AI fallback logic.
- **`weblineindia/n8n-Handle-WhatsApp-orders-FAQs-and-tracking-with-GPT-4o-Pinecone-and-Sheets`** — Multi-intent (`FAQ`, `ORDER`, `TRACK_ORDER`, `HUMAN_SUPPORT`) routing and Google Sheets sync, adapted here to **Google Gemini (`gemini-3.1-flash-lite`) + SmartLead DB + Google Sheets / Excel Online**.

## Imported n8n Workflows (`automation/`)

| Workflow File | Webhook Path | Purpose |
|---|---|---|
| [`automation/whapi_lead_qualification.json`](../automation/whapi_lead_qualification.json) | `POST /webhook/whapi-lead-qualifier` | Main Whapi.Cloud receiver: normalizes `messages[]`, forwards raw events to SmartLead `POST /webhooks/whapi` (DB + Excel Online outbox), runs Gemini 3.1 Flash-Lite or deterministic fallback scoring, forwards to Sheets CRM workflow, and triggers Hot Lead alerts. |
| [`automation/whapi_sheets_crm_sync.json`](../automation/whapi_sheets_crm_sync.json) | `POST /webhook/whapi-sheets-log` | Upserts qualified lead rows into Google Sheets (`GOOGLE_SHEET_ID` → `Leads` tab, matched on `Phone`). |
| [`automation/whapi_faq_and_order_tracker.json`](../automation/whapi_faq_and_order_tracker.json) | `POST /webhook/whapi-order-assistant` | E-commerce `FAQ` / `ORDER` / `TRACK_ORDER` / `HUMAN_SUPPORT` router with SmartLead DB sync and Sheets logging. |
| [`automation/owner_alerts.json`](../automation/owner_alerts.json) | `POST /webhook/owner-alert` | Sends owner email alerts on `Hot` leads or `needs_human` escalations when SMTP credentials are attached. |

## Quick Setup (Whapi.Cloud → n8n → SmartLead + Excel/Sheets)

1. **Open n8n** at `http://localhost:5678`, complete owner login if prompted, and verify **`WA-SmartLead - Whapi.Cloud AI Lead Qualification`** is **Active**.
2. **Add your credentials** in `.env` (or inside **Dashboard → Connect WhatsApp → Whapi.Cloud**):
   - `WHAPI_API_TOKEN` from [panel.whapi.cloud](https://panel.whapi.cloud) (scan WhatsApp QR — no Meta verification needed).
   - `GEMINI_API_KEY` (paid tier recommended for live customer data; deterministic scoring works automatically while blank).
   - `GOOGLE_SHEET_ID` (and attach Google Sheets OAuth2 credentials inside `WA-SmartLead - Whapi & LeadBot Google Sheets CRM` in n8n UI, or configure `credentials/google-service-account.json` for SmartLead `POST /automation/sync-sheets`).
3. **Expose local webhook via HTTPS** (for live Whapi delivery, e.g. `cloudflared tunnel --url http://localhost:5678`), then paste the HTTPS URL into **Connect WhatsApp → Whapi.Cloud** to auto-register `https://YOUR-TUNNEL/webhook/whapi-lead-qualifier` via `PATCH https://gate.whapi.cloud/settings`.
4. **Safety Controls**: `OBSERVE_ONLY_MODE=true`, `MANUAL_CHAT_ONLY=true`, and `AUTO_SEND_ENABLED=false` remain on by default so you can verify lead scoring and Excel/Sheets logging safely before enabling automated Whapi replies.
5. **Fetching Past WhatsApp Chats & `.txt` Exports into the Database**:
   - **Live Whapi History Fetch (`POST /automation/fetch-whapi-history`)**: Uses `GET /chats` and `GET /messages/list/{ChatID}` from **Connect WhatsApp → Whapi.Cloud → Fetch Existing WhatsApp Messages** to pull 1-on-1 messages into `contacts`, `messages` (`source='history'`), `excel_message_sync`, and `leads`.
   - **WhatsApp `.txt` Export (`POST /chats/import-export`)**: Upload Android/iOS `.txt` chat exports in **Connect WhatsApp → Older Chats > 6 Mo (.txt Fallback)** (or run `scripts/import_export_txt.py`) with automatic PII redaction and lead scoring.
