# WA SmartLead AI — O-Mission Crafting

WhatsApp Cloud API message capture, lead qualification, manual remarks and a lightweight dashboard API.

> **MVP mode:** conversations and replies stay manual in WhatsApp. This service receives and stores webhook events, analyses text and exposes lead data. It sends **no automatic replies** and does not initiate conversations.

## Architecture

```mermaid
flowchart TD
 A[Customer sends WhatsApp message] --> B[Meta WhatsApp Cloud API]
 B --> C[HTTPS FastAPI webhook]
 C --> D[Signature verification and deduplication]
 D --> E[(Database: leads, messages, remarks)]
 E --> F[Text analysis: Hot / Warm / Cold]
 F --> G[Dashboard API]
 G --> H[Lead details, chat history, insights, follow-ups and remarks]
```

## Features in this starter MVP

- Meta webhook verification at `GET /webhooks/whatsapp`.
- Incoming webhook receiver with optional `X-Hub-Signature-256` validation.
- Duplicate message protection using WhatsApp message IDs.
- Lead/contact creation and inbound message storage.
- Transparent keyword-based Hot/Warm/Cold, intent and sentiment baseline.
- Lead list/detail APIs, manual remarks, stage/owner/follow-up updates, summary metrics.
- SQLite locally; PostgreSQL supported through `DATABASE_URL`.
- No outbound WhatsApp API calls or automated replies.

## Run locally (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Set a long random `WHATSAPP_VERIFY_TOKEN` in `.env`. Set `WHATSAPP_APP_SECRET` to the Meta app secret before production. Then run:

```powershell
uvicorn backend.app:app --reload
```

Open `http://127.0.0.1:8000/docs`, `/health`, `/api/leads`, and `/api/dashboard/summary`.

## Meta Cloud API connection

1. Configure a Meta app with the WhatsApp product/use case and a business number.
2. Deploy the API to a public HTTPS host (Meta must be able to reach the callback).
3. Set `WHATSAPP_VERIFY_TOKEN` and `WHATSAPP_APP_SECRET` as host environment variables.
4. In Meta webhook configuration set callback URL to `https://YOUR-DOMAIN/webhooks/whatsapp` and enter the exact same verify token.
5. Verify and subscribe to the `messages` webhook field.
6. Send a test message to the connected business number and confirm it appears in `/api/leads`.

Webhook events are only captured after the integration is connected. The webhook does not retrieve historic WhatsApp chats; a separately supported export/import process is needed for any historical migration.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/webhooks/whatsapp` | Meta verification handshake |
| POST | `/webhooks/whatsapp` | Receive message events |
| GET | `/api/leads` | List/filter leads |
| GET | `/api/leads/{id}` | Lead, messages and remarks |
| POST | `/api/leads/{id}/remarks` | Add a manual remark |
| PATCH | `/api/leads/{id}` | Update stage, assigned person or follow-up |
| GET | `/api/dashboard/summary` | Dashboard counts |

Example remark body: `{"text":"Asked for premium package quotation; call back Friday.","author":"sales-team"}`.

## Stored data

- Lead: phone, WhatsApp profile name (if sent), source, category, intent, sentiment, stage, assigned person, follow-up date.
- Message: WhatsApp message ID, direction, type, text/body placeholder for non-text messages, timestamp.
- Remark: lead ID, remark, author and timestamp.

## Important limitations and next steps

This is a backend starter, not yet a production-ready dashboard. Before real customer use add authentication/role permissions, HTTPS deployment, PostgreSQL backups, retention/deletion controls, monitoring, rate limiting and database migrations. Restrict API access: customer phone numbers and chats are personal data.

The included classifier is a deterministic keyword baseline, not a trained LLM. It is intentionally cost-free for the first stage; an AI provider can be plugged into the analysis function after privacy, cost and accuracy review.

**No WhatsApp message is sent by this code.** The WhatsApp access token and phone number ID are reserved for a later, explicitly enabled outbound feature.
