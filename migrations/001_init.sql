-- 001_init: initial schema (docs/PROJECT.md §7.2).
-- Connection pragmas (WAL, foreign_keys, busy_timeout) are set in borgata.db.connection.
-- Never edit this file once applied; add a new migration instead.

-- Projects.
CREATE TABLE rackets (
  id               TEXT PRIMARY KEY,
  name             TEXT NOT NULL,
  trade            TEXT NOT NULL,                   -- plugin name
  front            TEXT NOT NULL,                   -- plugin name
  description      TEXT,
  blessed          INTEGER NOT NULL DEFAULT 0,
  status           TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active','paused','sitdown','archived')),
  priority         TEXT NOT NULL DEFAULT 'P3' CHECK (priority IN ('P1','P2','P3','P4')),
  crew             TEXT NOT NULL DEFAULT 'local' CHECK (crew IN ('local','claude')),
  consigliere_crew TEXT NOT NULL DEFAULT 'local' CHECK (consigliere_crew IN ('local','claude')),
  allow_escalation INTEGER NOT NULL DEFAULT 1,
  deadline         TEXT,
  racket_path      TEXT NOT NULL,
  context_path     TEXT NOT NULL,
  rules_path       TEXT NOT NULL,
  dossier_path     TEXT NOT NULL,
  associates       TEXT NOT NULL DEFAULT '[]',      -- JSON array
  settings         TEXT NOT NULL DEFAULT '{}',      -- JSON: git, vetting, capo_tools, limits, old_jobs
  last_progress_at TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

-- Tasks.
CREATE TABLE jobs (
  id          TEXT PRIMARY KEY,
  racket_id   TEXT NOT NULL REFERENCES rackets(id),
  parent_id   TEXT REFERENCES jobs(id),
  title       TEXT NOT NULL,
  description TEXT,
  source      TEXT NOT NULL CHECK (source IN ('don','consigliere')),
  status      TEXT NOT NULL DEFAULT 'backlog' CHECK (status IN (
                'backlog','ready','in_progress','vetting','in_review',
                'done','blocked','sitdown','failed','cancelled')),
  priority    INTEGER NOT NULL DEFAULT 3,           -- 1 = highest, within racket
  critical    INTEGER NOT NULL DEFAULT 0,           -- forces Claude crew
  attempts    INTEGER NOT NULL DEFAULT 0,
  crew_used   TEXT,
  claimed_by  TEXT,
  claimed_at  TEXT,
  due_at      TEXT,
  branch      TEXT,
  pr_url      TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  done_at     TEXT
);
CREATE INDEX idx_jobs_racket_status ON jobs(racket_id, status);

-- Runs (Capo hits, Consigliere ticks, Underboss agent ticks).
CREATE TABLE hits (
  id            TEXT PRIMARY KEY,
  racket_id     TEXT REFERENCES rackets(id),
  job_id        TEXT REFERENCES jobs(id),
  role          TEXT NOT NULL CHECK (role IN ('consigliere','capo','underboss')),
  crew          TEXT CHECK (crew IN ('local','claude')),
  model         TEXT NOT NULL,
  session_id    TEXT,                               -- Claude Code session, for --resume
  turf_path     TEXT,                               -- git worktree
  pid           INTEGER,
  status        TEXT NOT NULL CHECK (status IN ('queued','running','succeeded','failed','timeout','killed')),
  started_at    TEXT,
  heartbeat_at  TEXT,
  ended_at      TEXT,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  cost_usd      REAL,
  exit_reason   TEXT,
  result        TEXT,                               -- JSON structured result
  log_path      TEXT
);
CREATE INDEX idx_hits_status ON hits(status);

-- Reports: Consigliere -> Underboss. Short, high level, no secrets, no sit-down details.
CREATE TABLE kickups (
  id         TEXT PRIMARY KEY,
  racket_id  TEXT NOT NULL REFERENCES rackets(id),
  kind       TEXT NOT NULL CHECK (kind IN ('progress','blocked','sitdown_required','done','risk','daily')),
  urgency    TEXT NOT NULL DEFAULT 'normal' CHECK (urgency IN ('low','normal','high')),
  summary    TEXT NOT NULL,
  metrics    TEXT,                                  -- JSON
  created_at TEXT NOT NULL
);

-- HITL requests. Detail visible on the racket page only.
CREATE TABLE sitdowns (
  id          TEXT PRIMARY KEY,
  racket_id   TEXT NOT NULL REFERENCES rackets(id),
  job_id      TEXT REFERENCES jobs(id),
  thread_id   TEXT NOT NULL,                        -- LangGraph thread to resume
  question    TEXT NOT NULL,
  options     TEXT,                                 -- JSON array of suggested answers
  context     TEXT,
  urgency     TEXT NOT NULL DEFAULT 'normal' CHECK (urgency IN ('low','normal','high')),
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','cancelled')),
  answer      TEXT,
  created_at  TEXT NOT NULL,
  answered_at TEXT
);

-- Structured memory, namespaced: 'racket:<id>' or 'underboss'.
CREATE TABLE dossier (
  namespace  TEXT NOT NULL,
  key        TEXT NOT NULL,
  value      TEXT NOT NULL,                         -- JSON
  updated_at TEXT NOT NULL,
  PRIMARY KEY (namespace, key)
);

-- Events: wake-ups for the Underboss engine (and, via it, the agents).
CREATE TABLE whispers (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  type        TEXT NOT NULL,                        -- job_added, hit_finished, sitdown_answered, flag_changed, order, ...
  racket_id   TEXT,
  job_id      TEXT,
  payload     TEXT,
  created_at  TEXT NOT NULL,
  consumed_at TEXT
);

-- Audit log: append-only record of every state change and agent action.
CREATE TABLE ledger (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL,
  actor      TEXT NOT NULL,                         -- don | underboss | underboss_agent | lookout | recruiter | consigliere:<racket> | capo:<hit>
  racket_id  TEXT,
  job_id     TEXT,
  action     TEXT NOT NULL,
  detail     TEXT
);

-- Notifications sent over the Wire.
CREATE TABLE wires (
  id         TEXT PRIMARY KEY,
  level      TEXT NOT NULL CHECK (level IN ('P1','info')),
  channel    TEXT NOT NULL,                         -- plugin name, or 'books'
  racket_id  TEXT,
  dedupe_key TEXT NOT NULL,
  message    TEXT NOT NULL,
  status     TEXT NOT NULL CHECK (status IN ('sent','suppressed','failed')),
  created_at TEXT NOT NULL
);
CREATE INDEX idx_wires_dedupe ON wires(dedupe_key, created_at);

-- Global state: lying_low, bank_spent_today, underboss_heartbeat.
CREATE TABLE family (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
