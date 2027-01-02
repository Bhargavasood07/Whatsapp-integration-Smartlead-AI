# WA-SmartLead AI — O-Mission Crafting

WhatsApp Business AI lead tracking, conversation capture, AI analysis, and **Microsoft Excel Online Synchronization** implemented with FastAPI, background durable worker queues, Supabase PostgreSQL (with SQLite local fallback), and a multi-page Streamlit Owner Dashboard.

> **Manual Chat Mode Enforced:** `MANUAL_CHAT_ONLY=true`, `OBSERVE_ONLY_MODE=true`, and `AUTO_SEND_ENABLED=false` are enabled by default. All WhatsApp conversations stay 100% manual — the backend captures incoming/echo messages, classifies leads (`Hot` / `Warm` / `Cold`), stores every record permanently in the database, and appends rows to Excel Online without sending automated WhatsApp replies.

## Architecture

```mermaid
flowchart LR
    WA[WhatsApp Business] --> YC[YCloud Webhook /webhooks/ycloud]
    YC --> API[FastAPI Backend: signature verify + enqueue]
    API --> DB[(PostgreSQL / SQLite: events, messages, leads, jobs)]
    DB --> W[Background Worker: message_worker.py]
    W --> SCORE[Lead Scoring: Hot / Warm / Cold]
    W --> XLS[Excel Online Sync: WA-SmartLead-Messages.xlsx / WhatsAppMessages]
    DB --> UI[Streamlit Dashboard: /5_WhatsApp_Inbox + Leads + Reports]
```

## Key Components

| Component | Path | Purpose |
|---|---|---|
| Configuration | [`backend/app/config.py`](backend/app/config.py) | Microsoft Excel Online (`MS_*`), YCloud, Supabase/SQLite, and observe-only settings |
| Excel Online Service | [`backend/app/services/excel_online.py`](backend/app/services/excel_online.py) | MSAL OAuth2 (`Files.ReadWrite`), workbook/table provisioning, Microsoft Graph row append |
| Excel API Routes | [`backend/app/api/excel.py`](backend/app/api/excel.py) | `/integrations/excel/{status,configure,auth-url,callback,provision-workbook,sync-pending}` |
| YCloud Webhook | [`backend/app/api/webhooks.py`](backend/app/api/webhooks.py) | `POST /webhooks/ycloud`, `/webhooks/whatsapp`, `/webhooks/whapi`, & `/webhooks/openwa` durable queueing |
| OpenWA Client | [`backend/app/services/openwa.py`](backend/app/services/openwa.py) | Self-hosted `rmyndharis/OpenWA` `X-API-Key` gateway client, QR/pairing & history sync |
| n8n OpenWA Setup | [`docs/OPENWA_N8N_SETUP.md`](docs/OPENWA_N8N_SETUP.md) | Self-hosted OpenWA API key gateway + `WA-SmartLead - OpenWA AI Lead Qualification` workflow |
| Whapi.Cloud Client | [`backend/app/services/whapi.py`](backend/app/services/whapi.py) | No-Meta-approval Whapi.Cloud send, webhook setup, & chat history fetch |
| n8n Whapi Workflows | [`docs/WHAPI_N8N_SETUP.md`](docs/WHAPI_N8N_SETUP.md) | Whapi.Cloud lead qualification, Google Sheets CRM, & order/FAQ workflows |
| Background Worker | [`backend/app/workers/message_worker.py`](backend/app/workers/message_worker.py) | Deduplicated `sync_excel` job processor with retry tracking |
| Inbox & Chats API | [`backend/app/api/chats.py`](backend/app/api/chats.py) | `GET /chats/messages/inbox` (phone search, date & lead score filters, sync status) |
| WhatsApp Inbox UI | [`dashboard/pages/5_WhatsApp_Inbox.py`](dashboard/pages/5_WhatsApp_Inbox.py) | Latest WhatsApp messages, lead scores, filters, Excel Sync status & OAuth setup |
| Database Migration | [`database/migrations/006_excel_sync.sql`](database/migrations/006_excel_sync.sql) | Adds `excel_sync_status`, `excel_sync_attempts`, `excel_last_error`, `excel_synced_at`, `excel_row_index` |

## Excel Online Spreadsheet Structure

Workbook: **`WA-SmartLead-Messages.xlsx`** (OneDrive for Business / SharePoint)  
Formatted Excel Table: **`WhatsAppMessages`**

Columns (appended via `POST https://graph.microsoft.com/v1.0/me/drive/root:/WA-SmartLead-Messages.xlsx:/workbook/tables/WhatsAppMessages/rows/add`):

1. `Message ID`
2. `Customer Name`
3. `Phone Number`
4. `Message`
5. `Message Type`
6. `Direction` (`inbound` / `outbound`)
7. `Received At`
8. `Lead Score` (`Hot` / `Warm` / `Cold`)
9. `Excel Sync Status` (`Synced` / `Pending` / `Failed`)

> **Microsoft Account Requirement:** Microsoft Graph's Excel Workbook REST APIs support **Microsoft 365 Work/School accounts (OneDrive for Business / SharePoint)** and do **not** support personal Outlook/Hotmail/OneDrive accounts. Keep `MS_CLIENT_SECRET` and `MS_REFRESH_TOKEN` exclusively on the backend.

## Run Locally (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
Copy-Item .env.example .env

# Keep these safety settings intact:
# MANUAL_CHAT_ONLY=true
# OBSERVE_ONLY_MODE=true
# AUTO_SEND_ENABLED=false
```

Run the three processes in separate terminals:

```powershell
# Terminal 1 — FastAPI Backend
cd backend
..\.venv\Scripts\python.exe run_api.py

# Terminal 2 — Background Worker (processes webhook + sync_excel retry jobs)
cd backend
..\.venv\Scripts\python.exe -m app.workers.message_worker

# Terminal 3 — Streamlit Dashboard (includes WhatsApp Inbox)
cd dashboard
..\.venv\Scripts\python.exe -m streamlit run app.py --server.port 8501
```

## Database Migrations

Apply all migrations in `database/migrations/` in order (`001` through `006_excel_sync.sql`) when using Supabase PostgreSQL. When running in local demo mode (`LOCAL_DEMO_MODE=true`), SQLite initializes and migrates schema automatically on startup.

## Run Tests

```powershell
.\.venv\Scripts\python.exe -m compileall -q backend dashboard scripts tests
.\.venv\Scripts\python.exe -m pytest -v
```
