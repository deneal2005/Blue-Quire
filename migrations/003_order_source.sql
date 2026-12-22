-- Preserve the canonical idempotency reference after expired draft cleanup.
ALTER TABLE orders ADD COLUMN source_draft_id TEXT;
CREATE INDEX orders_shop_tracking_idx ON orders(shop_id, tracking_token_hash);
CREATE INDEX payments_order_provider_idx ON payments(shop_id, order_id, provider);
-- Retries with a new browser-generated key still resolve to the existing
-- Razorpay order rather than opening a second independently payable order.
CREATE TABLE payment_request_keys (
    shop_id TEXT NOT NULL REFERENCES shops(id) ON DELETE RESTRICT,
    request_key TEXT NOT NULL,
    payment_id TEXT NOT NULL REFERENCES payments(id) ON DELETE RESTRICT,
    PRIMARY KEY (shop_id, request_key)
);

-- The first verified payment time, not the order creation or later update time.
ALTER TABLE payments ADD COLUMN paid_at TEXT;
CREATE INDEX payments_shop_paid_at_idx ON payments(shop_id, paid_at);

ALTER TABLE refunds ADD COLUMN processed_at TEXT;
CREATE INDEX refunds_shop_processed_at_idx ON refunds(shop_id, processed_at);
CREATE INDEX refunds_provider_ref_id_idx ON refunds(provider_refund_id);
CREATE INDEX print_jobs_document_status_idx ON print_jobs(shop_id, document_id, status);
