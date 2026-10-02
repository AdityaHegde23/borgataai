-- 011_job_status_at: when a job entered its current status, for "in progress · 1h" on the
-- board (D-041). Kept by triggers, so every writer (tools, engine, Books) is covered.
-- Only the current stage is kept; no history.

ALTER TABLE jobs ADD COLUMN status_at TEXT;
UPDATE jobs SET status_at = updated_at;

CREATE TRIGGER jobs_status_at_insert
AFTER INSERT ON jobs
WHEN NEW.status_at IS NULL
BEGIN
  UPDATE jobs SET status_at = NEW.created_at WHERE id = NEW.id;
END;

CREATE TRIGGER jobs_status_at_update
AFTER UPDATE OF status ON jobs
WHEN NEW.status != OLD.status
BEGIN
  UPDATE jobs SET status_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = NEW.id;
END;
