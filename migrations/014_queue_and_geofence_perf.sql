CREATE INDEX IF NOT EXISTS orders_shop_status_created_idx ON orders(shop_id, status, created_at ASC, id ASC);
CREATE INDEX IF NOT EXISTS print_jobs_shop_status_prio_idx ON print_jobs(shop_id, status, priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS print_jobs_shop_printer_status_idx ON print_jobs(shop_id, target_printer, status);
