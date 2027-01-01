# Microsoft Excel Online Synchronization Setup

WA-SmartLead AI stores every incoming and outgoing WhatsApp message in PostgreSQL / SQLite first, then queues an asynchronous background job to append the message row into Microsoft Excel Online (`WA-SmartLead-Messages.xlsx` → table `WhatsAppMessages`).

An Excel or Microsoft Graph outage never drops incoming WhatsApp messages, and existing automated replies remain disabled (`MANUAL_CHAT_ONLY=true`, `OBSERVE_ONLY_MODE=true`, `AUTO_SEND_ENABLED=false`).

## 1. Microsoft Entra App Registration

1. Open [Microsoft Entra Admin Center](https://entra.microsoft.com/) and create a new **App registration**.
2. Choose organizational directory support (single-tenant or multitenant organizational accounts).
3. Copy the **Application (client) ID** into `EXCEL_CLIENT_ID`.
4. Under **Authentication**, enable **Allow public client flows** (Device Code login — no client secret needed).
5. Under **API permissions**, add Microsoft Graph **Delegated** permissions:
   - `Files.ReadWrite`
   - `User.Read`
   (Grant admin consent if required by your organization.)

> **Account Requirement:** Microsoft Graph Excel Workbook REST APIs support **Microsoft 365 Work / School (OneDrive for Business & SharePoint)** accounts, not personal Outlook / Hotmail / OneDrive accounts.

## 2. Backend Environment Variables

Generate a Fernet encryption key (never commit the real key to GitHub):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Add these variables to your `.env` / deployment secrets:

```env
EXCEL_SYNC_ENABLED=true
EXCEL_CLIENT_ID=YOUR_MICROSOFT_CLIENT_ID
EXCEL_TENANT_ID=organizations
EXCEL_TOKEN_ENCRYPTION_KEY=YOUR_GENERATED_FERNET_KEY
EXCEL_WORKBOOK_PATH=WA-SmartLead-Messages.xlsx
EXCEL_TABLE_NAME=WhatsAppMessages
```

## 3. Database Migration (Supabase PostgreSQL)

Apply `database/migrations/006_excel_online_sync.sql` in order after `001`–`005` using the Supabase SQL Editor. This creates:

- `excel_oauth_tokens` (Fernet-encrypted Microsoft refresh token storage)
- `excel_message_sync` (per-message Excel sync status, retry attempts, and error log)

When running locally in `LOCAL_DEMO_MODE=true`, SQLite creates and migrates these tables automatically on startup.

## 4. Create Workbook (Automatic or Manual)

- **Automatic**: After signing in on the dashboard, click **Create / Verify `WA-SmartLead-Messages.xlsx` Workbook** inside **WhatsApp Inbox → Connect Microsoft Excel Online**.
- **Manual**: Create `WA-SmartLead-Messages.xlsx` in your OneDrive for Business root with a formatted Excel Table named **`WhatsAppMessages`** containing columns `A1:I1`:

| Message ID | Customer Name | Phone Number | Message | Message Type | Direction | Received At | Lead Score | Excel Sync Status |

## 5. Connect & Verify End-to-End

1. Start/deploy the FastAPI API, background worker (`python -m app.workers.message_worker`), and Streamlit dashboard using the same `.env`.
2. Open **WhatsApp Inbox → Connect Microsoft Excel Online**, generate a Microsoft sign-in code, authorize at `https://microsoft.com/devicelogin` with your Microsoft 365 business account, and click **I've Approved Access — Finish Connection**.
3. Configure your YCloud webhook URL (`https://YOUR-API-DOMAIN/webhooks/ycloud`) subscribed to `whatsapp.inbound_message.received` and `whatsapp.smb.message.echoes`.
4. Send a real WhatsApp test message — it saves to the database immediately, appears in **WhatsApp Inbox**, scores the lead (`Hot` / `Warm` / `Cold`), and appends a row to **`WhatsAppMessages`** without duplicate entries.
