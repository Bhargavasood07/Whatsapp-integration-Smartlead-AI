# OpenWA Self-Hosted WhatsApp API Key + n8n Setup

This project integrates **[rmyndharis/OpenWA](https://github.com/rmyndharis/OpenWA)** as a free, self-hosted WhatsApp Web gateway with an auto-generated `X-API-Key`, zero Meta approval wait, built-in QR / 8-character pairing login, and full `wa-n8n` + SmartLead DB/Excel/Sheets synchronization.

## Architecture

1. **OpenWA Gateway (`http://localhost:2785`)**: Runs `ghcr.io/rmyndharis/openwa:latest` in Docker with persistent volume `openwa_data:/app/data` and `SSRF_ALLOWED_HOSTS=host.docker.internal,localhost,127.0.0.1` so local webhooks to n8n / SmartLead work cleanly.
2. **n8n Workflow (`automation/openwa_lead_qualification.json`)**:
   - Webhook Trigger: `POST /webhook/openwa-lead-qualifier` (`WA-SmartLead - OpenWA AI Lead Qualification`)
   - Normalizes OpenWA `message.received` / `message.sent` envelopes, skips `@g.us` / `@broadcast` / `@newsletter` / `isGroup` / `isStatusBroadcast`, and resolves `@lid` via `senderPhone`.
   - Syncs raw OpenWA events into SmartLead `POST /webhooks/openwa` (`contacts`, `messages`, `excel_message_sync`).
   - Qualifies inbound customer text with Gemini (if `GEMINI_API_KEY` is configured) or deterministic Hot/Warm/Cold fallback, forwards to Google Sheets CRM & Owner Alerts, and gates automated `POST /api/sessions/{sessionId}/messages/send-text` behind `OBSERVE_ONLY_MODE` / `MANUAL_CHAT_ONLY` / `AUTO_SEND_ENABLED`.
3. **SmartLead API Endpoints (`backend/app/api/automation.py` & `webhooks.py`)**:
   - `POST /webhooks/openwa` — HMAC-SHA256 (`X-OpenWA-Signature: sha256=<hex>`) or `?secret=` verification, normalization, single-user lock filter, durable job queue.
   - `POST /automation/connect-openwa` — Health check, create/start session, register n8n/direct webhook, persist `OPENWA_*` env keys.
   - `GET /automation/openwa-session` — Live session status + PNG QR data URL (`qrCode`) when `qr_ready`.
   - `POST /automation/openwa-pairing-code` — Generate an 8-character WhatsApp Linked Devices code for a phone number.
   - `POST /automation/fetch-openwa-history` — Pull 1-on-1 chats & message history into `messages` (`source='history'`), `excel_message_sync`, and `leads`.

## Connecting Your WhatsApp Business App

1. Open the SmartLead Dashboard at `http://localhost:8501` -> **Connect WhatsApp** -> **OpenWA (Self-Hosted API Key)** tab (or open OpenWA Dashboard directly at `http://localhost:2785`).
2. Scan the QR code from **WhatsApp Business on your phone -> Linked Devices -> Link a Device** (or expand **Link with 8-Character Phone Pairing Code** and enter your phone number with country code, e.g. `9198XXXXXXXX`).
3. Once status shows `ready`, send a test WhatsApp message to/from your phone to observe real-time capture in **WhatsApp Inbox**, **Chat History and AI**, **Lead Management**, and **n8n Executions (`http://localhost:5678`)**.
4. Keep `OPENWA_API_KEY` (stored in `/app/data/.api-key` inside the container and `.env`) out of source control.
