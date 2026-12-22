-- Time-window analytics across all shops (shop-local indices remain in place).
CREATE INDEX IF NOT EXISTS orders_platform_created_idx ON orders(created_at);
CREATE INDEX IF NOT EXISTS payments_platform_paid_idx ON payments(paid_at) WHERE status IN ('paid','captured');
CREATE INDEX IF NOT EXISTS audit_platform_created_idx ON audit_log(created_at DESC);
