-- 015_follow: Jimmy says whether he is waiting for a reply (§8.10).
-- high: keep listening. mid: ask if Don needs anything else, then listen.
-- low: go quiet until Don says Jimmy.

ALTER TABLE questions ADD COLUMN follow TEXT NOT NULL DEFAULT 'low';
