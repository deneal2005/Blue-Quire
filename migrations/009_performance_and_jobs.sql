ALTER TABLE sessions ADD COLUMN last_seen_at TEXT;

CREATE INDEX IF NOT EXISTS orders_shop_created_id_idx ON orders(shop_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS orders_shop_payment_status_idx ON orders(shop_id, payment_status, status);
CREATE INDEX IF NOT EXISTS payments_shop_created_id_idx ON payments(shop_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS payments_shop_claimed_idx ON payments(shop_id, status, claimed_at);
CREATE INDEX IF NOT EXISTS refunds_shop_created_id_idx ON refunds(shop_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS documents_shop_storage_idx ON documents(shop_id, storage_name);
CREATE INDEX IF NOT EXISTS print_jobs_agent_status_idx ON print_jobs(shop_id, agent_id, status);
CREATE INDEX IF NOT EXISTS print_job_attempts_job_state_idx ON print_job_attempts(print_job_id, state);
CREATE INDEX IF NOT EXISTS shop_members_user_active_idx ON shop_members(user_id, is_active);
CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions(user_id);
CREATE INDEX IF NOT EXISTS notifications_shop_aud_created_idx ON notifications(shop_id, audience, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS audit_shop_created_id_idx ON audit_log(shop_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS background_jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    shop_id TEXT,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'completed', 'failed', 'dead')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    run_after TEXT NOT NULL,
    locked_at TEXT,
    worker_id TEXT,
    last_error TEXT,
    idempotency_key TEXT UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS background_jobs_ready_idx ON background_jobs(status, run_after, created_at);
