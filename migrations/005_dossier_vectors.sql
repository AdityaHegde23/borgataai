-- 005_dossier_vectors: embeddings for hybrid dossier search (docs/PROJECT.md §7.4, Phase 7).
-- Derived like the rest of the dossier index: rebuildable from the markdown at any time.
-- float32 little-endian BLOBs scored by brute-force cosine within one namespace (as D-019).
-- `sha` is the dossier_pages sha the vector was made from; a vector whose sha no longer
-- matches its page is stale, ignored by search and replaced on the next embed.
CREATE TABLE dossier_vectors (
  namespace TEXT NOT NULL,                          -- 'racket:<id>' or 'underboss'
  page      TEXT NOT NULL,
  model     TEXT NOT NULL,                          -- embedding model (vector space)
  dim       INTEGER NOT NULL,
  vector    BLOB NOT NULL,
  sha       TEXT NOT NULL,
  PRIMARY KEY (namespace, page, model)
);
