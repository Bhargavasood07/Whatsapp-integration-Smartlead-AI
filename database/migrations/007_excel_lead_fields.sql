-- Extended WhatsApp order & qualification fields for Excel storage & dashboard analysis
ALTER TABLE leads
    ADD COLUMN IF NOT EXISTS client_name      TEXT,
    ADD COLUMN IF NOT EXISTS sender_name      TEXT,
    ADD COLUMN IF NOT EXISTS rate             TEXT,
    ADD COLUMN IF NOT EXISTS quality          TEXT,
    ADD COLUMN IF NOT EXISTS order_size       TEXT,
    ADD COLUMN IF NOT EXISTS service_needed   TEXT,
    ADD COLUMN IF NOT EXISTS delivery_through TEXT;
