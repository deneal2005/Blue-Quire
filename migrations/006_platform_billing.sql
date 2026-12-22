-- What shops pay Blue Quire. Kept apart from payments/refunds, which are
-- customer money that belongs to each shop.
CREATE TABLE plans (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    tagline TEXT NOT NULL DEFAULT '',
    price_paise INTEGER NOT NULL CHECK (price_paise >= 0),
    monthly_orders INTEGER NOT NULL CHECK (monthly_orders > 0),
    monthly_pages INTEGER NOT NULL CHECK (monthly_pages > 0),
    sort_order INTEGER NOT NULL
);
INSERT INTO plans(id, name, tagline, price_paise, monthly_orders, monthly_pages, sort_order) VALUES
    ('free', 'Free', 'Put your QR on the counter and take real orders at no cost.', 0, 50, 2500, 0),
    ('starter', 'Starter', 'Stop searching WhatsApp. Every order arrives with its file, settings and price.', 19900, 500, 25000, 1),
    ('growth', 'Growth', 'Handle the daily rush. Customers place their own orders while you keep printing.', 49900, 1500, 75000, 2),
    ('pro', 'Pro', 'Ready for exam season and bulk jobs, at our lowest price per order.', 99900, 4000, 200000, 3);

CREATE TABLE billing_rules (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    trial_days INTEGER NOT NULL DEFAULT 30 CHECK (trial_days BETWEEN 0 AND 365),
    trial_plan_id TEXT NOT NULL DEFAULT 'growth' REFERENCES plans(id),
    grace_days INTEGER NOT NULL DEFAULT 5 CHECK (grace_days BETWEEN 0 AND 60),
    warn_percent INTEGER NOT NULL DEFAULT 80 CHECK (warn_percent BETWEEN 1 AND 100),
    pause_percent INTEGER NOT NULL DEFAULT 110 CHECK (pause_percent BETWEEN 100 AND 1000),
    extra_orders INTEGER NOT NULL DEFAULT 100 CHECK (extra_orders BETWEEN 1 AND 100000),
    extra_pages INTEGER NOT NULL DEFAULT 5000 CHECK (extra_pages BETWEEN 1 AND 10000000),
    extra_price_paise INTEGER NOT NULL DEFAULT 9900 CHECK (extra_price_paise >= 0),
    payment_instructions TEXT NOT NULL DEFAULT ''
);
INSERT INTO billing_rules(id) VALUES (1);

CREATE TABLE shop_billing (
    shop_id TEXT PRIMARY KEY REFERENCES shops(id) ON DELETE CASCADE,
    trial_started_at TEXT NOT NULL,
    trial_ends_at TEXT NOT NULL,
    requested_plan_id TEXT, -- a plan id, or 'extra' for an extra pack
    requested_at TEXT
);
-- Shops that joined before billing existed get the same free first month.
INSERT INTO shop_billing(shop_id, trial_started_at, trial_ends_at)
    SELECT id, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'), strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '+30 days') FROM shops;

-- Append-only ledger. A mistake is voided, never edited or deleted, and a
-- shop's current plan is always derived from the entries that remain.
CREATE TABLE platform_payments (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL REFERENCES shops(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (kind IN ('plan', 'extra')),
    plan_id TEXT REFERENCES plans(id),
    months INTEGER CHECK (months BETWEEN 1 AND 12),
    orders INTEGER CHECK (orders > 0),
    pages INTEGER CHECK (pages > 0),
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    method TEXT NOT NULL CHECK (method IN ('upi', 'bank', 'cash', 'other', 'complimentary')),
    reference TEXT NOT NULL DEFAULT '',
    received_on TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    recorded_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    voided_at TEXT,
    void_reason TEXT,
    CHECK ((kind = 'plan' AND plan_id IS NOT NULL AND months IS NOT NULL) OR (kind = 'extra' AND orders IS NOT NULL AND pages IS NOT NULL))
);
CREATE INDEX platform_payments_shop_idx ON platform_payments(shop_id, period_end);
CREATE INDEX platform_payments_received_idx ON platform_payments(received_on);

-- One row per paid order, fixed when it is first paid.
CREATE TABLE order_usage (
    order_id TEXT PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE,
    shop_id TEXT NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
    pages INTEGER NOT NULL CHECK (pages >= 0),
    counted_at TEXT NOT NULL
);
CREATE INDEX order_usage_shop_idx ON order_usage(shop_id, counted_at);
