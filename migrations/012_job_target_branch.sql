-- 012_job_target_branch: the branch a job's work merges into (D-042). NULL: the racket's
-- work branch (rackets.settings git.work_branch), else its base branch.

ALTER TABLE jobs ADD COLUMN target_branch TEXT;
