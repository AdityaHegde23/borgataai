-- 010_jobs_stay_cancelled: a job Don deleted (status 'cancelled') stays cancelled, whatever
-- finishes later: a Capo hit ending, a sit-down resuming, a PR being polled. Updates that
-- would move it out of 'cancelled' are skipped, not errors, so late writers don't crash.

CREATE TRIGGER jobs_stay_cancelled
BEFORE UPDATE OF status ON jobs
WHEN OLD.status = 'cancelled' AND NEW.status != 'cancelled'
BEGIN
  SELECT RAISE(IGNORE);
END;
