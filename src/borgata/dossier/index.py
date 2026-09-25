"""The derived dossier index in SQLite: pages, links, FTS5, vectors (§7.4).

The markdown is the source of truth. `rebuild` recreates a namespace's rows from the files;
`reindex_page` refreshes one page after a write. Both join the caller's transaction if one
is open. Only the namespace given is ever touched.

Given an embedder, each also (re)embeds the namespace's pages whose vector is missing or
stale (`vectors.embed_pending`), after the lexical rows are in. That step never raises, so a
down embedder leaves search lexical and is retried on the next call. Vectors of removed or
changed pages are dropped with or without an embedder.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import structlog

from borgata.db import ledger
from borgata.dossier import vectors
from borgata.dossier.namespace import check_namespace, ensure_tx, racket_id_of
from borgata.dossier.pages import Page, page_path, parse_page, read_pages
from borgata.embeddings import Embedder

log = structlog.get_logger(__name__)


def rebuild(
    conn: sqlite3.Connection,
    namespace: str,
    wiki_dir: Path,
    *,
    actor: str = "underboss",
    embedder: Embedder | None = None,
) -> int:
    """Drop and recreate the namespace's index from `wiki_dir`. Idempotent. Returns pages.

    Vectors of unchanged pages are kept (they are keyed by content sha)."""
    check_namespace(namespace)
    pages = read_pages(wiki_dir)
    with ensure_tx(conn):
        _delete_namespace(conn, namespace)
        for page in pages.values():
            _insert(conn, namespace, page)
        vectors.prune(conn, namespace)
        ledger.write(
            conn,
            actor,
            "dossier_reindex",
            racket_id=racket_id_of(namespace),
            detail={"namespace": namespace, "pages": len(pages)},
        )
    _embed(conn, namespace, embedder)
    log.info("dossier_rebuilt", namespace=namespace, pages=len(pages))
    return len(pages)


def reindex_page(
    conn: sqlite3.Connection,
    namespace: str,
    wiki_dir: Path,
    page: str,
    *,
    embedder: Embedder | None = None,
) -> bool:
    """Refresh one page's rows from its file (removing them if the file is gone).

    Returns True if anything changed. Unchanged content (same sha) is a no-op for the
    lexical rows; with an embedder, pending vectors are still caught up.
    """
    changed = _reindex(conn, namespace, wiki_dir, page)
    _embed(conn, namespace, embedder)
    return changed


def _reindex(conn: sqlite3.Connection, namespace: str, wiki_dir: Path, page: str) -> bool:
    check_namespace(namespace)
    path = page_path(wiki_dir, page)
    parsed = parse_page(page, path.read_text(errors="replace")) if path.is_file() else None
    with ensure_tx(conn):
        row = conn.execute(
            "SELECT sha FROM dossier_pages WHERE namespace = ? AND page = ?", (namespace, page)
        ).fetchone()
        if parsed is not None and row is not None and row["sha"] == parsed.sha:
            return False
        if parsed is None and row is None:
            return False
        _delete_page(conn, namespace, page)
        if parsed is not None:
            _insert(conn, namespace, parsed)
    return True


def sync(
    conn: sqlite3.Connection,
    namespace: str,
    wiki_dir: Path,
    *,
    actor: str = "underboss",
    embedder: Embedder | None = None,
) -> list[str]:
    """Incremental rebuild: reindex pages whose content changed (e.g. Don's hand edits)
    and drop rows for deleted files. Ledgered only when something changed."""
    check_namespace(namespace)
    on_disk = set(read_pages(wiki_dir))
    changed: list[str] = []
    with ensure_tx(conn):
        for page in sorted(on_disk | set(page_names(conn, namespace))):
            if _reindex(conn, namespace, wiki_dir, page):
                changed.append(page)
        if changed:
            ledger.write(
                conn,
                actor,
                "dossier_reindex",
                racket_id=racket_id_of(namespace),
                detail={"namespace": namespace, "pages": len(changed)},
            )
    _embed(conn, namespace, embedder)
    return changed


def page_names(conn: sqlite3.Connection, namespace: str) -> list[str]:
    rows = conn.execute(
        "SELECT page FROM dossier_pages WHERE namespace = ? ORDER BY page", (namespace,)
    )
    return [r["page"] for r in rows]


def _embed(conn: sqlite3.Connection, namespace: str, embedder: Embedder | None) -> None:
    if embedder is not None:
        vectors.embed_pending(conn, namespace, embedder)


def _insert(conn: sqlite3.Connection, namespace: str, page: Page) -> None:
    conn.execute(
        "INSERT INTO dossier_pages (namespace, page, title, kind, summary, updated, tokens, sha) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            namespace,
            page.name,
            page.title,
            None if page.special else page.kind,
            None if page.special else page.summary,
            None if page.special else page.updated,
            page.tokens,
            page.sha,
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO dossier_links (namespace, src, dst) VALUES (?, ?, ?)",
        [(namespace, page.name, dst) for dst in page.links if dst != page.name],
    )
    if not page.special:  # index.md is read whole at muster; log.md is noise for search
        conn.execute(
            "INSERT INTO dossier_fts (namespace, page, title, body) VALUES (?, ?, ?, ?)",
            (namespace, page.name, page.title, page.body),
        )


def _delete_page(conn: sqlite3.Connection, namespace: str, page: str) -> None:
    for table, column in (("dossier_pages", "page"), ("dossier_links", "src")):
        conn.execute(f"DELETE FROM {table} WHERE namespace = ? AND {column} = ?", (namespace, page))
    conn.execute("DELETE FROM dossier_fts WHERE namespace = ? AND page = ?", (namespace, page))
    vectors.delete_page(conn, namespace, page)  # its content changed or it is gone


def _delete_namespace(conn: sqlite3.Connection, namespace: str) -> None:
    for table in ("dossier_pages", "dossier_links", "dossier_fts"):
        conn.execute(f"DELETE FROM {table} WHERE namespace = ?", (namespace,))
