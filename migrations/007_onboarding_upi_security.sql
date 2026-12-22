-- A shop that signs up by itself cannot receive customer files until an
-- administrator has checked it. Shops that already exist are approved.
ALTER TABLE shops ADD COLUMN approved_at TEXT;
UPDATE shops SET approved_at = created_at;
ALTER TABLE billing_rules ADD COLUMN signups_open INTEGER NOT NULL DEFAULT 1 CHECK (signups_open IN (0, 1));
ALTER TABLE billing_rules ADD COLUMN upi_id TEXT NOT NULL DEFAULT '';

-- How a staff-confirmed payment arrived, and what the customer told the shop.
-- A claim is never proof of payment: only staff can mark an order paid.
ALTER TABLE payments ADD COLUMN method TEXT CHECK (method IN ('cash', 'upi'));
ALTER TABLE payments ADD COLUMN customer_reference TEXT;
ALTER TABLE payments ADD COLUMN claimed_at TEXT;
UPDATE payments SET method = 'cash' WHERE provider = 'counter';

ALTER TABLE users ADD COLUMN totp_secret TEXT;
ALTER TABLE users ADD COLUMN totp_enabled_at TEXT;
ALTER TABLE users ADD COLUMN totp_last_step INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN recovery_codes_json TEXT NOT NULL DEFAULT '[]';

CREATE TABLE password_resets (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
