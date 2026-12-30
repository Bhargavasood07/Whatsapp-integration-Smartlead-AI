# WA-SmartLead AI — O-Mission Crafting

Hybrid WhatsApp Business AI assistant implementing the **WA-SmartLead AI Final Implementation Plan** (coexistence via YCloud Free, Python FastAPI, Supabase PostgreSQL + pgvector, Gemini 3.1 Flash-Lite + `gemini-embedding-001` 768d, self-hosted n8n, Google Sheets CRM, and Streamlit owner dashboard).

> **Check on Day 1:** Confirm in YCloud that the **Free plan** supports WhatsApp Business App **coexistence with history sharing** for your number before connecting. History sharing is offered **only once** and cannot be changed later.

## Architecture

- **FastAPI (`backend/app/main.py`)**: Verifies `YCloud-Signature` HMAC-SHA256 on the raw body, stores events + queues jobs atomically in Postgres (`events` + `jobs`), serves authenticated API routes for approvals, inbox, leads, and knowledge base.
- **Background Worker (`backend/app/workers/message_worker.py`)**: Postgres job queue worker (`FOR UPDATE SKIP LOCKED`, no Redis needed). Handles inbound messages, coexistence history and owner echoes, then debounces the latest thread before marketing analysis and lead updates.
- **Hybrid Rule Engine (`backend/app/services/rules.py`)**: Deterministic code rules decide `skip`, `alert_owner`, `template_draft`, `send`, or `draft`. Starts in **draft-only mode** (`AUTO_SEND_ENABLED=false`).
- **Lead Scoring (`backend/app/services/scoring.py`)**: Gemini classifies the latest thread as business-related or casual, extracts intent, sentiment, urgency and requirements, then deterministic Python rules score leads (`Hot` / `Warm` / `Cold`).
- **Supabase + pgvector (`database/migrations/001_initial_schema.sql`)**: Source of truth for contacts, messages (never overwritten), leads, drafts, approved facts (`vector(768)`), customer memory, events, jobs, and auto-reply logs.
- **Streamlit Dashboard (`dashboard/`)**: Owner login, Approvals, Inbox (with Pause/Resume), Leads CRM, and Knowledge Base editor.
- **n8n Workflows (`automation/*.json`)**: Owner alerts, follow-up reminders, Google Sheets CRM sync, and daily digest.

## Supabase Auth configuration (Python FastAPI)

This repository's API and worker are Python/FastAPI, not a Node.js or Deno server. The API therefore does **not** install `@supabase/server` or `supabase-js`; those are JavaScript/TypeScript packages. Instead, the FastAPI owner guard can validate Supabase Auth access tokens against the project's JWKS endpoint using PyJWT's cryptographic support.

Configure these values in your local root `.env` (never commit real keys):

```dotenv
SUPABASE_URL=https://jiuhdglevnklffwetuij.supabase.co
SUPABASE_PUBLISHABLE_KEY=sb_publishable_REPLACE_WITH_YOUR_PUBLISHABLE_KEY
SUPABASE_SECRET_KEY=sb_secret_REPLACE_WITH_YOUR_SECRET_KEY
SUPABASE_JWKS_URL=https://jiuhdglevnklffwetuij.supabase.co/auth/v1/.well-known/jwks.json
```

- The publishable key is intended for client-side/API identification; it is not an authentication token.
- Keep `SUPABASE_SECRET_KEY` private. It is an administrative API key and must never be placed in frontend code or committed to Git.
- `SUPABASE_JWKS_URL` is used to verify the signature, issuer, audience and expiry of Supabase Auth user access tokens. The secret API key is **not** used as a JWT signing key.
- Set `OWNER_EMAIL` to the email address of the owner account in Supabase Auth. Protected FastAPI routes accept either the existing local owner JWT or a valid Supabase Auth access token whose email matches `OWNER_EMAIL`; other Supabase users are denied.
- When calling a protected FastAPI route with a Supabase session, send `Authorization: Bearer <access_token>`. The existing username/password login continues to work.
- PostgreSQL reads and writes continue to use `DATABASE_URL` through psycopg. Use Supabase Dashboard → Connect → Session pooler to get the database connection string; the REST publishable/secret keys are not substitutes for this connection string.
- `npx skills add supabase/server` is an optional AI coding-agent skill, not an application dependency. Install `@supabase/server` only if a separate JavaScript/TypeScript backend or Supabase Edge Function is added.

The backend reports `supabase_auth_enabled: true` from `/health` when both `SUPABASE_URL` and `SUPABASE_JWKS_URL` are configured. Server-side REST clients are available from `app.services.supabase_client`: `get_supabase_public_client()` uses the publishable key and `get_supabase_admin_client()` uses the secret key (or legacy service-role key). The admin client must remain server-only. The current lead/message persistence path continues to use PostgreSQL directly through `DATABASE_URL`.

## Single-lead manual-analysis mode

Set these values in .env for the single-customer workflow:

```dotenv
TARGET_LEAD_PHONE=+91XXXXXXXXXX
TARGET_LEAD_NAME=
MANUAL_CHAT_ONLY=true
OBSERVE_ONLY_MODE=true
AUTO_SEND_ENABLED=false
ANALYSIS_DEBOUNCE_SECONDS=30
GEMINI_API_KEY=your_gemini_api_key
```

- TARGET_LEAD_PHONE must be the customer's full international WhatsApp number (E.164 format), not the O-Mission business number. Only inbound messages, phone-app echoes and history events for this number are accepted; other message events are acknowledged and ignored. A phone number is strongly recommended; profile-name-only matching cannot reliably associate outbound echoes.
- After the quiet period, Gemini analyses the latest messages in English, Hindi or Hinglish. Casual/personal conversations are excluded from marketing leads. Business conversations update intent, sentiment, urgency, keywords, product interest, quantity, target date, lead score and follow-up time.
- MANUAL_CHAT_ONLY=true is a backend hard lock. It blocks the worker send job, direct WhatsApp send API, draft approval sends and dashboard automation modes other than observe. The app analyses and displays the lead, but does not send WhatsApp messages.
- A real GEMINI_API_KEY is required for production AI classification. LOCAL_DEMO_MODE=true is only a deterministic local fallback and is not the production AI classifier.

## Repository Structure

```
wa-smartlead-ai/
├── backend/
│   ├── app/
│   │   ├── main.py, config.py, db.py, auth.py, schemas.py, logging_utils.py
│   │   ├── api/         webhooks.py, auth.py, chats.py, drafts.py, leads.py, knowledge.py
│   │   ├── services/    ycloud.py, gemini.py, memory.py, scoring.py, rules.py, takeover.py, sheets.py
│   │   └── workers/     history_import.py, message_worker.py
│   ├── requirements.txt
│   └── Dockerfile
├── dashboard/           app.py, api_client.py, pages/
├── automation/          followups.json, owner_alerts.json, sheets_sync.json, daily_report.json
├── database/migrations/ 001_initial_schema.sql … 005_marketing_insights.sql
├── knowledge_base/      faq.md, pricing_policy.md, escalation_policy.md
├── scripts/             import_export_txt.py, seed_knowledge.py, run_eval.py, backup.sh
├── data/                (gitignored chat exports + sample_eval_questions.json)
├── tests/               pytest unit & API tests
└── infra/               docker-compose.yml, Caddyfile
```

## Local Setup

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -r backend/requirements.txt
cp .env.example .env
# Set TARGET_LEAD_PHONE to the customer's E.164 WhatsApp number and configure YCloud, Supabase and GEMINI_API_KEY credentials.
# Keep MANUAL_CHAT_ONLY=true and OBSERVE_ONLY_MODE=true for this manual-analysis setup.
```

### Generate an Owner Password Hash (recommended over plaintext)
```bash
python -c "import sys; sys.path.insert(0,'backend'); from app.auth import hash_password; print(hash_password('YOUR_STRONG_PASSWORD'))"
```

### Run Database Migrations
Run every migration in Supabase SQL Editor, in order:
1. `database/migrations/001_initial_schema.sql`
2. `database/migrations/002_seed_knowledge.sql`
3. `database/migrations/003_mvp_observe_only.sql`
4. `database/migrations/004_automation_settings.sql`
5. `database/migrations/005_marketing_insights.sql`

### Run Locally
```bash
# Terminal 1: FastAPI backend
cd backend && uvicorn app.main:app --reload --port 8000

# Terminal 2: Background worker
cd backend && python -m app.workers.message_worker

# Terminal 3: Streamlit dashboard
cd dashboard && streamlit run app.py
```

### Run Tests
```bash
pytest -v
```

## Production Deployment (2 GB RAM VPS in India)

1. Point your domain DNS `A` record to the VPS IP.
2. Open only ports `22`, `80`, and `443` in the firewall.
3. Copy `.env` and `credentials/google-service-account.json` to the VPS.
4. Start the stack:
   ```bash
   docker compose -f infra/docker-compose.yml --env-file .env up -d --build
   ```
5. Subscribe these YCloud webhooks **before** connecting coexistence (the single-lead filter intentionally ignores other event types):
   - `whatsapp.inbound_message.received`
   - `whatsapp.smb.history`
   - `whatsapp.smb.message.echoes`
6. Import the JSON workflows from `automation/` into n8n and attach your Supabase Postgres, Google Sheets Service Account, and SMTP credentials.
7. Schedule nightly encrypted backups (Supabase Free has a 500 MB DB limit):
   ```cron
   0 2 * * * /opt/wa-smartlead-ai/scripts/backup.sh >> /var/log/wa_backup.log 2>&1
   ```

## Safety, Privacy & API Verification Notes

- **YCloud API & Webhook Verified**: Uses `POST https://api.ycloud.com/v2/whatsapp/messages/sendDirectly` with `X-API-Key` header and verifies `YCloud-Signature: t=<unix>,s=<hex>` using HMAC-SHA256 over `<t>.<raw_body>` with constant-time comparison and replay timestamp tolerance.
- **Gemini Paid Tier**: Required for live customer conversations so data is not used to train Google products. Embeddings use `gemini-embedding-001` with `output_dimensionality=768` and L2 normalization.
- **Opt-out & Takeover**: `STOP` immediately sets `opted_out = true`. Owner replies from the phone app (`whatsapp.smb.message.echoes`) pause the bot for 12 hours.
- **12-Month Budget Target**: ₹12,000 total (VPS ₹6,000 + domain ₹900 + Gemini ₹2,500 + Meta fees ₹1,500 + contingency ₹1,100; YCloud Free, Supabase Free, n8n self-hosted, Google Sheets, SSL, GitHub = ₹0).
