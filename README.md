# WA-SmartLead AI — O-Mission Crafting

Hybrid WhatsApp Business AI assistant implementing the **WA-SmartLead AI Final Implementation Plan** (coexistence via YCloud Free, Python FastAPI, Supabase PostgreSQL + pgvector, Gemini 3.1 Flash-Lite + `gemini-embedding-001` 768d, self-hosted n8n, Google Sheets CRM, and Streamlit owner dashboard).

> **Check on Day 1:** Confirm in YCloud that the **Free plan** supports WhatsApp Business App **coexistence with history sharing** for your number before connecting. History sharing is offered **only once** and cannot be changed later.

## Architecture

- **FastAPI (`backend/app/main.py`)**: Verifies `YCloud-Signature` HMAC-SHA256 on the raw body, stores events + queues jobs atomically in Postgres (`events` + `jobs`), serves authenticated API routes for approvals, inbox, leads, and knowledge base.
- **Background Worker (`backend/app/workers/message_worker.py`)**: Postgres job queue worker (`FOR UPDATE SKIP LOCKED`, no Redis needed). Handles live inbound messages, coexistence history sync (never replies), phone-app echoes (pauses bot for 12h), contact sync, and delivery updates.
- **Hybrid Rule Engine (`backend/app/services/rules.py`)**: Deterministic code rules decide `skip`, `alert_owner`, `template_draft`, `send`, or `draft`. Starts in **draft-only mode** (`AUTO_SEND_ENABLED=false`).
- **Lead Scoring (`backend/app/services/scoring.py`)**: Deterministic Python scoring (`Hot` / `Warm` / `Cold`).
- **Supabase + pgvector (`database/migrations/001_initial_schema.sql`)**: Source of truth for contacts, messages (never overwritten), leads, drafts, approved facts (`vector(768)`), customer memory, events, jobs, and auto-reply logs.
- **Streamlit Dashboard (`dashboard/`)**: Owner login, Approvals, Inbox (with Pause/Resume), Leads CRM, and Knowledge Base editor.
- **n8n Workflows (`automation/*.json`)**: Owner alerts, follow-up reminders, Google Sheets CRM sync, and daily digest.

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
├── database/migrations/ 001_initial_schema.sql, 002_seed_knowledge.sql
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
# Fill in your keys in .env (keep AUTO_SEND_ENABLED=false for the first 2 weeks!)
```

### Generate an Owner Password Hash (recommended over plaintext)
```bash
python -c "import sys; sys.path.insert(0,'backend'); from app.auth import hash_password; print(hash_password('YOUR_STRONG_PASSWORD'))"
```

### Run Database Migrations
Run in Supabase SQL Editor (in order):
1. `database/migrations/001_initial_schema.sql`
2. `database/migrations/002_seed_knowledge.sql`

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
5. Subscribe YCloud webhooks **before** connecting coexistence:
   - `whatsapp.inbound_message.received`
   - `whatsapp.smb.history`
   - `whatsapp.smb.message.echoes`
   - `whatsapp.smb.app.state.sync`
   - `whatsapp.message.updated`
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
