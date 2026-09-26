-- 003_family_sitdowns: questions the Underboss agent asks Don at family level (§8.9).
-- Shown on the Books' home page. Racket sit-downs stay in `sitdowns`.

CREATE TABLE family_sitdowns (
  id          TEXT PRIMARY KEY,
  question    TEXT NOT NULL,
  options     TEXT,                                 -- JSON array of suggested answers
  urgency     TEXT NOT NULL DEFAULT 'normal' CHECK (urgency IN ('low','normal','high')),
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','cancelled')),
  answer      TEXT,
  created_at  TEXT NOT NULL,
  answered_at TEXT
);
