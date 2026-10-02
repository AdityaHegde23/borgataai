"""Where a dossier's database lives (D-037): next to its files, never in the family DB.

A racket keeps everything Borgata knows about it in its own folder (D-037):

    <racket>/.borgata/
      racket.yaml, rules.md, context.md   config: Don's to commit (or not)
      dossier/raw/, dossier/wiki/         documents and knowledge base: git-ignored by default
      local/index.db, local/checkpoints.db  machine state: always git-ignored

The Underboss's dossier is `<dossiers_root>/underboss/` with its index.db inside. Each
`index.db` holds that one dossier's facts and derived search index (and, for a racket, its
old-jobs index). The dossier code keeps using plain
table names: `bind` attaches the right `index.db` to the connection as schema `store`, and
the family DB no longer has these tables (migration 009), so the names resolve there.

Isolation is physical: a connection sees at most one dossier's store at a time, and each
store records the namespace it belongs to, so binding it to another namespace is refused.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from borgata.dossier.namespace import DossierError, check_namespace, racket_namespace

if TYPE_CHECKING:
    from borgata.models import Racket

SCHEMA = "store"
INDEX_DB = "index.db"
RACKET_DIR = ".borgata"
DOSSIER_DIR = "dossier"
LOCAL_DIR = "local"
VERSION = 1

# Kept out of git without changing anything git tracks: this file ignores itself too.
GITIGNORE = """# Borgata (D-037). racket.yaml, rules.md and context.md here are yours to commit.
# The knowledge base (documents + wiki). Delete this line to share it through git:
dossier/
# Machine state: search index and agent memory. Never commit.
local/
.gitignore
"""

_DDL = """
CREATE TABLE IF NOT EXISTS store.store_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS store.dossier (
  namespace TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (namespace, key)
);
CREATE TABLE IF NOT EXISTS store.dossier_pages (
  namespace TEXT NOT NULL, page TEXT NOT NULL, title TEXT NOT NULL, kind TEXT, summary TEXT,
  updated TEXT, tokens INTEGER NOT NULL, sha TEXT NOT NULL, PRIMARY KEY (namespace, page)
);
CREATE TABLE IF NOT EXISTS store.dossier_links (
  namespace TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL,
  PRIMARY KEY (namespace, src, dst)
);
CREATE INDEX IF NOT EXISTS store.idx_dossier_links_dst ON dossier_links(namespace, dst);
CREATE VIRTUAL TABLE IF NOT EXISTS store.dossier_fts USING fts5(
  namespace UNINDEXED, page UNINDEXED, title, body, tokenize = 'porter unicode61'
);
CREATE TABLE IF NOT EXISTS store.dossier_vectors (
  namespace TEXT NOT NULL, page TEXT NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL,
  vector BLOB NOT NULL, sha TEXT NOT NULL, PRIMARY KEY (namespace, page, model)
);
CREATE TABLE IF NOT EXISTS store.old_jobs (
  racket_id TEXT NOT NULL, sha TEXT NOT NULL, subject TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '[]',
  insertions INTEGER NOT NULL DEFAULT 0, deletions INTEGER NOT NULL DEFAULT 0,
  doc_len INTEGER NOT NULL DEFAULT 0, committed_at TEXT NOT NULL, indexed_at TEXT NOT NULL,
  PRIMARY KEY (racket_id, sha)
);
CREATE VIRTUAL TABLE IF NOT EXISTS store.old_jobs_fts USING fts5(
  racket_id UNINDEXED, sha UNINDEXED, subject, body, files,
  tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS store.old_job_vectors (
  racket_id TEXT NOT NULL, sha TEXT NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL,
  vector BLOB NOT NULL, PRIMARY KEY (racket_id, sha, model),
  FOREIGN KEY (racket_id, sha) REFERENCES old_jobs(racket_id, sha) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS store.old_jobs_state (
  racket_id TEXT PRIMARY KEY, last_sha TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
  indexed_at TEXT NOT NULL
);
"""


def racket_dir(racket_path: Path) -> Path:
    """A racket's dossier: `<racket>/.borgata/dossier/`."""
    return racket_path / RACKET_DIR / DOSSIER_DIR


def local_dir(dossier_dir: Path) -> Path:
    """Where a dossier's machine state lives: `.borgata/local/` for a racket, the dossier
    folder itself otherwise (the Underboss's, test folders)."""
    if dossier_dir.name == DOSSIER_DIR and dossier_dir.parent.name == RACKET_DIR:
        return dossier_dir.parent / LOCAL_DIR
    return dossier_dir


def hide_from_git(dossier: Path) -> None:
    """Keep the racket's dossier and local state out of git, touching no tracked file."""
    ignore = dossier.parent / ".gitignore"
    ignore.parent.mkdir(parents=True, exist_ok=True)
    if not ignore.exists():
        ignore.write_text(GITIGNORE)


def bind(conn: sqlite3.Connection, dossier_dir: Path, namespace: str) -> None:
    """Make `dossier_dir/index.db` the connection's store (creating it on first use).
    A no-op if it already is; swaps out another dossier's store otherwise."""
    check_namespace(namespace)
    path = (local_dir(dossier_dir) / INDEX_DB).resolve()
    current = attached(conn)
    if current == path:
        _check_owner(conn, path, namespace)
        return
    if conn.in_transaction:
        raise DossierError("can't switch dossiers inside a transaction")
    if current is not None:
        conn.execute(f"DETACH DATABASE {SCHEMA}")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn.execute(f"ATTACH DATABASE ? AS {SCHEMA}", (str(path),))
    try:
        conn.execute(f"PRAGMA {SCHEMA}.journal_mode = WAL")
        conn.executescript(f"BEGIN IMMEDIATE;{_DDL};COMMIT;")
        owner = _claim(conn, namespace)
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute(f"DETACH DATABASE {SCHEMA}")
        raise
    if owner != namespace:
        conn.execute(f"DETACH DATABASE {SCHEMA}")
        raise DossierError(f"{path} belongs to {owner!r}, not {namespace!r}")


def _check_owner(conn: sqlite3.Connection, path: Path, namespace: str) -> None:
    row = conn.execute(f"SELECT value FROM {SCHEMA}.store_meta WHERE key = 'namespace'").fetchone()
    if row is None or row[0] != namespace:
        raise DossierError(f"{path} belongs to {row[0] if row else None!r}, not {namespace!r}")


def bind_racket(conn: sqlite3.Connection, racket: Racket) -> None:
    """Bind a racket's own store (its facts and old-jobs index)."""
    bind(conn, racket.dossier_path, racket_namespace(racket.id))


def attached(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == SCHEMA:
            return Path(row[2]).resolve() if row[2] else None
    return None


def _claim(conn: sqlite3.Connection, namespace: str) -> str:
    conn.execute(
        f"INSERT OR IGNORE INTO {SCHEMA}.store_meta (key, value) VALUES ('namespace', ?)",
        (namespace,),
    )
    conn.execute(
        f"INSERT OR IGNORE INTO {SCHEMA}.store_meta (key, value) VALUES ('version', ?)",
        (str(VERSION),),
    )
    return str(
        conn.execute(f"SELECT value FROM {SCHEMA}.store_meta WHERE key = 'namespace'").fetchone()[0]
    )
