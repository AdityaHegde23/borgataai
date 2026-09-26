-- Old jobs: per-racket index of past commits for similar-work retrieval (docs/PROJECT.md §12).
-- Every row carries its racket_id and every query filters on it; nothing crosses rackets.

-- One past commit on a racket's base branch (merge commits are skipped).
CREATE TABLE old_jobs (
  racket_id    TEXT NOT NULL REFERENCES rackets(id),
  sha          TEXT NOT NULL,
  subject      TEXT NOT NULL,
  body         TEXT NOT NULL DEFAULT '',
  files        TEXT NOT NULL DEFAULT '[]',          -- JSON array of paths (within old_jobs.sources)
  insertions   INTEGER NOT NULL DEFAULT 0,
  deletions    INTEGER NOT NULL DEFAULT 0,
  doc_len      INTEGER NOT NULL DEFAULT 0,          -- lexical tokens, for per-racket BM25
  committed_at TEXT NOT NULL,
  indexed_at   TEXT NOT NULL,
  PRIMARY KEY (racket_id, sha)
);

-- Full-text index over subject, body and files. BM25 statistics are computed per racket in
-- code (fts5's bm25() would use table-wide statistics, i.e. other rackets' commits).
CREATE VIRTUAL TABLE old_jobs_fts USING fts5(
  racket_id UNINDEXED,
  sha UNINDEXED,
  subject,
  body,
  files,
  tokenize = 'unicode61 remove_diacritics 2'
);

-- Embeddings (v2, semantic): float32 little-endian BLOBs, scored by brute-force cosine.
CREATE TABLE old_job_vectors (
  racket_id TEXT NOT NULL,
  sha       TEXT NOT NULL,
  model     TEXT NOT NULL,
  dim       INTEGER NOT NULL,
  vector    BLOB NOT NULL,
  PRIMARY KEY (racket_id, sha, model),
  FOREIGN KEY (racket_id, sha) REFERENCES old_jobs(racket_id, sha) ON DELETE CASCADE
);

-- Where each racket's index stands: last indexed base-branch commit and the sources used.
CREATE TABLE old_jobs_state (
  racket_id  TEXT PRIMARY KEY REFERENCES rackets(id),
  last_sha   TEXT NOT NULL,
  sources    TEXT NOT NULL DEFAULT '[]',            -- JSON array; a change triggers a rebuild
  indexed_at TEXT NOT NULL
);
