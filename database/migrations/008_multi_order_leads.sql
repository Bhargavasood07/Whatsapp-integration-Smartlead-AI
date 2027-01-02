-- 008: Support multiple distinct orders per contact cleanly in separate rows
-- while preserving pause privacy per contact / worker.

ALTER TABLE leads ADD COLUMN IF NOT EXISTS order_number INTEGER NOT NULL DEFAULT 1;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS order_key TEXT NOT NULL DEFAULT 'order-1';
ALTER TABLE leads ADD COLUMN IF NOT EXISTS order_label TEXT;

UPDATE leads
SET order_label = COALESCE(
    NULLIF(order_label, ''),
    'Order #' || CAST(COALESCE(order_number, 1) AS TEXT) || COALESCE(' · ' || NULLIF(COALESCE(service_needed, product_interest), ''), '')
)
WHERE order_label IS NULL OR order_label = '';

ALTER TABLE leads DROP CONSTRAINT IF EXISTS leads_contact_id_key;

CREATE UNIQUE INDEX IF NOT EXISTS idx_leads_contact_order_number
    ON leads (contact_id, order_number);

CREATE INDEX IF NOT EXISTS idx_leads_contact_order_key
    ON leads (contact_id, order_key);
