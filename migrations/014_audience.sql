-- 014_audience: Don holds an Audience with Jimmy (§8.10).
-- `channel` splits a typed question (books) from a spoken one (audience).
-- `spoken` is the short line Kokoro says; `answer` is the full text on the Books.
-- The scheduled Underboss tick answers only `books`. It never reads the notebook.

ALTER TABLE questions ADD COLUMN spoken TEXT;
ALTER TABLE questions ADD COLUMN channel TEXT NOT NULL DEFAULT 'books'
  CHECK (channel IN ('books', 'audience'));
