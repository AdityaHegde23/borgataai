-- 013_job_chains: serial numbers per racket and dependencies between jobs (D-043).
-- `seq` is #1, #2, … within a racket, given on insert by a trigger. `job_deps` says which
-- jobs must finish (done or cancelled) before a job may start. Parent/child (splits) stay
-- in jobs.parent_id: a parent with open children is an umbrella and never runs itself.

ALTER TABLE jobs ADD COLUMN seq INTEGER;

UPDATE jobs SET seq = (
  SELECT COUNT(*) FROM jobs AS j2
  WHERE j2.racket_id = jobs.racket_id
    AND (j2.created_at < jobs.created_at OR (j2.created_at = jobs.created_at AND j2.id <= jobs.id))
);

CREATE UNIQUE INDEX idx_jobs_racket_seq ON jobs(racket_id, seq);

CREATE TRIGGER jobs_seq_insert
AFTER INSERT ON jobs
WHEN NEW.seq IS NULL
BEGIN
  UPDATE jobs
  SET seq = (SELECT COALESCE(MAX(seq), 0) + 1 FROM jobs WHERE racket_id = NEW.racket_id)
  WHERE id = NEW.id;
END;

CREATE TABLE job_deps (
  job_id     TEXT NOT NULL REFERENCES jobs(id),
  depends_on TEXT NOT NULL REFERENCES jobs(id),
  PRIMARY KEY (job_id, depends_on),
  CHECK (job_id != depends_on)
);
CREATE INDEX idx_job_deps_on ON job_deps(depends_on);
