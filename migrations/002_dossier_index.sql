-- 002_dossier_index: derived dossier index (docs/PROJECT.md §7.4).
-- Rebuildable from the markdown under <dossier>/wiki/ at any time; the files are the truth.
-- namespace is 'racket:<id>' or 'underboss', as in the `dossier` facts table.

-- One row per wiki page (index and log included, with NULL kind/summary).
CREATE TABLE dossier_pages (
  namespace TEXT NOT NULL,
  page      TEXT NOT NULL,                          -- slug, e.g. 'context' or 'modules/auth'
  title     TEXT NOT NULL,
  kind      TEXT,
  summary   TEXT,
  updated   TEXT,                                   -- frontmatter `updated`, ISO-8601
  tokens    INTEGER NOT NULL,                       -- approximate (chars / 4)
  sha       TEXT NOT NULL,                          -- sha256 of the file's content
  PRIMARY KEY (namespace, page)
);

-- [[links]] between pages; backlinks are the same rows read by dst.
CREATE TABLE dossier_links (
  namespace TEXT NOT NULL,
  src       TEXT NOT NULL,
  dst       TEXT NOT NULL,
  PRIMARY KEY (namespace, src, dst)
);
CREATE INDEX idx_dossier_links_dst ON dossier_links(namespace, dst);

-- Full-text search (BM25) over topic pages; index.md and log.md are not in it.
CREATE VIRTUAL TABLE dossier_fts USING fts5(
  namespace UNINDEXED,
  page UNINDEXED,
  title,
  body,
  tokenize = 'porter unicode61'
);
