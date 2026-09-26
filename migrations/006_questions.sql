-- 006_questions: Don asks the Underboss "what's going on?" on the Books (§3.2, #55).
-- The Underboss agent answers from kick-ups, the Books' state and its own dossier.

CREATE TABLE questions (
  id          TEXT PRIMARY KEY,
  question    TEXT NOT NULL,
  answer      TEXT,
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered')),
  answered_by TEXT,                                 -- underboss_agent | template
  created_at  TEXT NOT NULL,
  answered_at TEXT
);
CREATE INDEX idx_questions_created ON questions(created_at);
