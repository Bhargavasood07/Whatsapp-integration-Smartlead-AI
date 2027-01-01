# O-Mission Crafting — Escalation & Safety Policy

## Immediate Owner Escalation (No AI Reply)
- Complaints about order quality, delays, or missing items
- Refund, cancellation, or replacement requests
- Payment disputes or unverified payment screenshots
- Explicit requests to speak to a human/owner
- Abusive, threatening, or harassing messages

## Human Takeover
- When the owner replies directly from the WhatsApp Business phone app (`whatsapp.smb.message.echoes`), the bot automatically pauses on that chat for **12 hours**.
- The owner can also manually pause or resume any chat from the Streamlit dashboard.

## Opt-Out Handling
- If a customer sends `STOP` (or `UNSUBSCRIBE` / `OPT OUT`), mark `opted_out = true` immediately.
- Send zero further automated or marketing messages to opted-out contacts.

## Transparency & Privacy
- Tell customers they may receive automated replies and can request a person.
- Do not store or transmit raw phone numbers/addresses to Gemini when importing older chat exports.
- Use the **paid Gemini API tier** for live customer data so content is not used to train models.
