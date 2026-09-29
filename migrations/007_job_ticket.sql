-- 007_job_ticket: an outside reference on a job, e.g. "PROJ-123" or "#45" (D-028).
-- A job with a ticket branches as <prefix><ticket-slug>-<job-id> and its PR title is
-- prefixed "[<ticket>] ". Imported GitHub issues carry "#<number>" (D-029).

ALTER TABLE jobs ADD COLUMN ticket TEXT;
CREATE INDEX idx_jobs_racket_ticket ON jobs(racket_id, ticket);
