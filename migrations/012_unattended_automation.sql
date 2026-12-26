ALTER TABLE print_jobs ADD COLUMN pinned_printer TEXT;
ALTER TABLE print_jobs ADD COLUMN retry_after TEXT;
ALTER TABLE print_agents ADD COLUMN scan_requested_at TEXT;
