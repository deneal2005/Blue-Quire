-- Lists sorted by newest first, for one shop.
CREATE INDEX IF NOT EXISTS orders_shop_created_idx ON orders(shop_id, created_at DESC);
CREATE INDEX IF NOT EXISTS payments_shop_created_idx ON payments(shop_id, created_at DESC);
-- Lookups by one side of a link: signing in and out, removing old uploads, print history.
CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions(user_id);
CREATE INDEX IF NOT EXISTS shop_members_user_idx ON shop_members(user_id);
CREATE INDEX IF NOT EXISTS documents_draft_only_idx ON documents(draft_id);
CREATE INDEX IF NOT EXISTS print_job_attempts_job_idx ON print_job_attempts(print_job_id);
