# WhatsApp → Excel Online setup

This repository captures **all new live inbound customer messages** delivered by the configured YCloud webhook. It does not import historical chats. PostgreSQL is the source of truth; the worker appends each new inbound message to Excel Online.

## 1. Microsoft Entra app registration

1. Open https://entra.microsoft.com/ and create an App registration.
2. Choose the account type that supports organizational directories (single tenant if only one Microsoft 365 tenant will use it, or multitenant if needed).
3. Copy the Application (client) ID into `EXCEL_CLIENT_ID`.
4. Under Authentication, enable **Allow public client flows** (device code).
5. Under API permissions, add Microsoft Graph **Delegated** permissions: `Files.ReadWrite` and `User.Read`. The device-code request also asks for `offline_access`.
6. Admin consent may be required by your organization's Microsoft 365 policy.

The Excel workbook API requires delegated work/school access; app-only permissions are not supported for these workbook operations.

## 2. Create the workbook

In the same Microsoft 365 account that will approve the connection, create an Excel workbook in the OneDrive for Business root named `WA-SmartLead-Messages.xlsx`.

On the first worksheet, enter these exact headers in cells A1:I1:

| Message ID | Customer Name | Phone Number | Message | Message Type | Direction | Received At | Lead Score | Excel Sync Status |
|---|---|---|---|---|---|---|---|---|

Select A1:I1 (and optionally a blank second row), choose Insert → Table, tick **My table has headers**, then set the table name to **WhatsAppMessages** under Table Design. Keep the workbook as .xlsx.

If you put the workbook in a folder, set `EXCEL_WORKBOOK_PATH` to its relative OneDrive path, for example `Documents/WA-SmartLead-Messages.xlsx`.

## 3. Configure backend secrets

Copy the Excel settings from `.env.example` into the deployment's secret environment:

- `EXCEL_CLIENT_ID`: Entra application client ID.
- `EXCEL_TENANT_ID`: your tenant GUID, or `organizations`.
- `EXCEL_TOKEN_ENCRYPTION_KEY`: generate using the command below and keep it unchanged.
- `EXCEL_WORKBOOK_PATH`: OneDrive-relative workbook path.
- `EXCEL_TABLE_NAME=WhatsAppMessages`.

Generate the encryption key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Never commit the real `.env`, client secrets, refresh tokens, or encryption key. No client secret is needed for this public-client device-code flow.

## 4. Apply database migration and deploy

Run `database/migrations/006_excel_online_sync.sql` against the same Supabase PostgreSQL database used by `DATABASE_URL`. Then install updated Python requirements and deploy the API, dashboard, and background worker from the same commit.

## 5. Connect Microsoft from the dashboard

1. Sign in to the existing owner dashboard.
2. Open **WhatsApp Inbox** from the Streamlit multipage navigation.
3. Expand **Connect Microsoft Excel Online** and choose **Generate Microsoft sign-in code**.
4. Open the Microsoft sign-in page, enter the code, and approve the requested delegated permissions using the Microsoft 365 business account that owns the workbook.
5. Return to the dashboard and click **I've approved access — finish connection**. If Microsoft is still processing consent, wait briefly and check again.

The refresh token is encrypted with Fernet and stored in the `excel_oauth_tokens` table. Access tokens are refreshed server-side.

## 6. Configure YCloud webhook

In YCloud, set the webhook URL to the publicly reachable API URL plus `/webhooks/ycloud`. Subscribe to:
- `whatsapp.inbound_message.received`
- `whatsapp.smb.message.echoes` (optional; used to show owner replies in the website inbox)

Set the matching YCloud webhook signing secret as `YCLOUD_WEBHOOK_SECRET`. The previous `TARGET_LEAD_PHONE` / `TARGET_LEAD_NAME` single-contact filter is no longer applied: all supported live inbound customer messages are accepted.

## 7. Verify end-to-end

1. Ensure API and worker are healthy and the Excel connection status is connected.
2. Send a new message from a separate WhatsApp number to the business number.
3. Confirm the message appears in the website's WhatsApp Inbox.
4. Confirm a row with the same WhatsApp message ID appears in the Excel table.

A message is first persisted in PostgreSQL and then queued for Excel. If Microsoft Graph is temporarily unavailable, the durable worker retries the job. Existing historical messages are not backfilled by this feature.

## Notes

- The Excel workbook API supports OneDrive for Business / SharePoint workbooks, not consumer OneDrive.
- This implementation uses delegated `Files.ReadWrite` because Microsoft Graph does not support application permissions for Excel workbook operations.
- Do not expose the Microsoft refresh token or encryption key to Streamlit/browser code.
- Automated WhatsApp replies remain disabled by the existing observe-only/manual-chat settings.
