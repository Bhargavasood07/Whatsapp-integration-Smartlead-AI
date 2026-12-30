# WA SmartLead AI — O-Mission Crafting

WhatsApp Cloud API message capture, AI insights, editable remarks, follow-up management, and an integrated Web Dashboard served directly by FastAPI.

> **MVP mode:** conversations and replies remain manual on WhatsApp. This application receives and stores webhook events, analyses incoming text (`Hot` / `Warm` / `Cold`, intent, sentiment, keywords), and surfaces lead cards, chat history, editable remarks, and follow-ups on the web dashboard. It sends **no automatic replies**.

## Architecture

```mermaid
flowchart TD
 A[Customer sends WhatsApp message] --> B[Meta WhatsApp Cloud API]
 B --> C[HTTPS FastAPI Webhook: /webhooks/whatsapp]
 C --> D[X-Hub-Signature-256 Verification & Deduplication]
 D --> E[(Database: leads, messages, remarks)]
 E --> F[Text Analysis: Hot / Warm / Cold, Intent, Sentiment, Keywords]
 F --> G[JWT-Protected REST API + Built-in Web Dashboard /]
 G --> H[Lead Cards, Chat History, AI Insights, Editable Remarks & Follow-ups]
```

## What's Included

- **WhatsApp Business App Coexistence Support (`POST /webhooks/whatsapp`)**:
  - Live incoming customer messages (`messages`) with AI intent/sentiment/Hot-Warm-Cold scoring.
  - **Business-App Message Echoes (`smb_message_echoes`)** so manual replies typed inside the WhatsApp Business mobile app appear on the timeline automatically.
  - **Optional Historical Chat & Contact Synchronisation (`history`, `smb_app_state_sync`)** with message direction detection, group chat filtering, and chronological timeline sorting.
  - **Duplicate-Event Protection & Conversation Grouping**: Event-level (`webhook_events`) + message-ID deduplication and normalized phone matching (`+91...` / `91...`).
  - **Setup Note**: Connecting an existing WhatsApp Business App number requires **Meta Embedded Signup through an eligible Meta Solution Partner or Tech Provider** (history sharing is optional depending on provider & onboarding choice).
- **Integrated Web Dashboard (`/`)**: Login gate, KPI summary cards, Hot/Warm/Cold donut & pipeline stage charts, filterable **Lead Cards**, **Day-Grouped Chronological Conversation Timeline**, **AI Insights**, **Editable Remarks** (create/edit/delete), **Follow-Up Queue**, and **WhatsApp Coexistence Status + Simulator + `.txt` Fallback Importer**.
- **JWT Authentication (`/api/auth/login`)**: Protects all `/api/*` endpoints.
- **Meta Webhook Verification & Security**: `GET /webhooks/whatsapp` verification handshake + `POST /webhooks/whatsapp` with HMAC `X-Hub-Signature-256` validation and message deduplication.
- **Database Support**: Zero-config SQLite locally (`smartlead.db`) and PostgreSQL via `DATABASE_URL` with automatic schema migration.
- **Automated Test Suite (`pytest`)**: Covers auth, Meta webhook verification, HMAC signatures, deduplication, editable remarks, follow-ups, and chat export import.

## Run Locally (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env with your DASHBOARD_USERNAME, DASHBOARD_PASSWORD, JWT_SECRET, WHATSAPP_VERIFY_TOKEN

# Optional: seed 5 sample leads to preview the dashboard immediately
python scripts/seed_sample.py

uvicorn backend.app:app --reload
```

Open:
- **Web Dashboard:** `http://127.0.0.1:8000/`
- **Swagger / OpenAPI Docs:** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`

## API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Web Dashboard UI |
| GET | `/health` | Service, DB & Meta webhook readiness check |
| POST | `/api/auth/login` | Owner JWT login |
| GET | `/webhooks/whatsapp` | Meta verification handshake |
| POST | `/webhooks/whatsapp` | Receive Meta message events (`X-Hub-Signature-256`) |
| GET | `/api/leads` | List/filter leads (`category`, `stage`, `follow_up_status`, `search`) |
| GET | `/api/leads/{id}` | Lead details, conversation history, AI insights & remarks |
| PATCH | `/api/leads/{id}` | Update stage, category, assigned owner, follow-up date & status |
| POST | `/api/leads/{id}/remarks` | Add a remark |
| PATCH | `/api/leads/{id}/remarks/{remark_id}` | Edit an existing remark |
| DELETE | `/api/leads/{id}/remarks/{remark_id}` | Delete a remark |
| POST | `/api/messages/capture` | Log manual outbound reply or test inbound message |
| POST | `/api/messages/import-export` | Import older WhatsApp `.txt` chat exports |
| GET | `/api/coexistence/status` | Coexistence Embedded Signup readiness, telemetry & webhook log |
| POST | `/api/coexistence/simulate` | Simulate Meta Coexistence events (inbound, echo, history, contacts) |
| GET | `/api/dashboard/summary` | KPI, category, stage, sentiment & keyword metrics |

## Run Tests

```powershell
pytest -v
```
