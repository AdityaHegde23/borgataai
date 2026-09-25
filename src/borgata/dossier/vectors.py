"""Page embeddings for hybrid dossier search (§7.4, Phase 7).

One vector per (namespace, page, model) in `dossier_vectors`, made from the page's title,
summary and body and tagged with the page's sha, so an unchanged page is never re-embedded
and a changed one is ignored until it is. index.md and log.md are never embedded (as with
FTS). Vectors are derived data: rebuildable from the markdown, like the rest of the index.

Embedding is best effort. `embed_pending` never raises: if the embedder is down, the pages
stay lexical-only and are picked up by the next write, sync or rebuild. Every query here
filters on one namespace; nothing reads another namespace's vectors.
"""

from __future__ import annotations

import sqlite3

import structlog

from borgata.dossier.namespace import ensure_tx
from borgata.dossier.pages import SPECIAL
from borgata.embeddings import BATCH, Embedder, cosine, embed_one, pack, unpack

log = structlog.get_logger(__name__)

MAX_TEXT_CHARS = 4000  # about 1,000 tokens: a whole capped page's gist, well inside nomic's window
_SPECIAL = tuple(sorted(SPECIAL))


def page_text(title: str, summary: str | None, body: str) -> str:
    """What gets embedded for one page, trimmed to a sane size."""
    parts = [title, summary or "", body]
    return "\n\n".join(p.strip() for p in parts if p and p.strip())[:MAX_TEXT_CHARS]


def pending(conn: sqlite3.Connection, namespace: str, model: str) -> list[sqlite3.Row]:
    """Topic pages with no vector for `model` made from their current content."""
    return conn.execute(
        "SELECT p.page, p.sha, p.title, p.summary, f.body FROM dossier_pages p "
        "JOIN dossier_fts f ON f.namespace = p.namespace AND f.page = p.page "
        "WHERE p.namespace = ? AND p.page NOT IN (?, ?) AND NOT EXISTS ("
        "SELECT 1 FROM dossier_vectors v WHERE v.namespace = p.namespace "
        "AND v.page = p.page AND v.model = ? AND v.sha = p.sha) ORDER BY p.page",
        (namespace, *_SPECIAL, model),
    ).fetchall()


def embed_pending(conn: sqlite3.Connection, namespace: str, embedder: Embedder) -> int:
    """(Re)embed this namespace's pages whose vector is missing or stale. Returns how many
    were stored. Never raises: a failure is logged and retried next time."""
    try:
        rows = pending(conn, namespace, embedder.model)
        stored = 0
        for start in range(0, len(rows), BATCH):
            stored += _embed_batch(conn, namespace, embedder, rows[start : start + BATCH])
        return stored
    except Exception as exc:  # embedding must never break a write or a sync
        log.warning("dossier_embed_failed", namespace=namespace, error=str(exc)[:200])
        return 0


def _embed_batch(
    conn: sqlite3.Connection, namespace: str, embedder: Embedder, rows: list[sqlite3.Row]
) -> int:
    texts = [page_text(r["title"], r["summary"], r["body"]) for r in rows]
    vectors = embedder.embed(texts)
    if len(vectors) != len(rows):
        raise ValueError("embedder returned the wrong number of vectors")
    with ensure_tx(conn):
        for row, vector in zip(rows, vectors, strict=True):
            conn.execute(
                "INSERT OR REPLACE INTO dossier_vectors "
                "(namespace, page, model, dim, vector, sha) VALUES (?, ?, ?, ?, ?, ?)",
                (namespace, row["page"], embedder.model, len(vector), pack(vector), row["sha"]),
            )
    return len(rows)


def delete_page(conn: sqlite3.Connection, namespace: str, page: str) -> None:
    conn.execute("DELETE FROM dossier_vectors WHERE namespace = ? AND page = ?", (namespace, page))


def prune(conn: sqlite3.Connection, namespace: str) -> int:
    """Drop this namespace's vectors whose page is gone, special, or changed since."""
    cur = conn.execute(
        "DELETE FROM dossier_vectors WHERE namespace = ? AND (page IN (?, ?) OR NOT EXISTS ("
        "SELECT 1 FROM dossier_pages p WHERE p.namespace = dossier_vectors.namespace "
        "AND p.page = dossier_vectors.page AND p.sha = dossier_vectors.sha))",
        (namespace, *_SPECIAL),
    )
    return cur.rowcount


def similar(
    conn: sqlite3.Connection, namespace: str, query: str, embedder: Embedder, *, limit: int
) -> list[tuple[str, float]]:
    """(page, cosine) over this namespace's current vectors, best first. Raises if the
    embedder fails; the caller falls back to lexical."""
    if not query.strip():
        return []
    q = embed_one(embedder, query[:MAX_TEXT_CHARS])
    rows = conn.execute(
        "SELECT v.page, v.dim, v.vector FROM dossier_vectors v "
        "JOIN dossier_pages p ON p.namespace = v.namespace AND p.page = v.page AND p.sha = v.sha "
        "WHERE v.namespace = ? AND v.model = ? AND v.page NOT IN (?, ?)",
        (namespace, embedder.model, *_SPECIAL),
    ).fetchall()
    scored = [(r["page"], cosine(q, unpack(r["vector"]))) for r in rows if r["dim"] == len(q)]
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[:limit]
