"""Semantic old-jobs search (v2): embeddings in SQLite, brute-force cosine in Python (§12).

Vectors are float32 BLOBs in `old_job_vectors`, keyed by racket, commit and embedding model.
A racket holds at most a few thousand commits, so scanning its own vectors is fast enough and
needs no extension (the spec's sqlite-vec is replaced by this; the index stays per racket).

The embedders and vector helpers live in `borgata.embeddings` (shared with the dossier) and
are re-exported here.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence

from borgata.embeddings import (
    BATCH,
    Embedder,
    EmbedError,
    FakeEmbedder,
    OllamaEmbedder,
    cosine,
    embed_one,
    pack,
    unpack,
)

__all__ = [
    "BATCH",
    "MAX_TEXT_CHARS",
    "EmbedError",
    "Embedder",
    "FakeEmbedder",
    "OllamaEmbedder",
    "cosine",
    "doc_text",
    "embed_rows",
    "missing",
    "pack",
    "search",
    "store",
    "unpack",
]

MAX_TEXT_CHARS = 2000


def doc_text(subject: str, body: str, files: Sequence[str]) -> str:
    """What gets embedded for one commit: message and the files it touched."""
    text = subject
    if body:
        text += "\n\n" + body
    if files:
        text += "\n\nFiles: " + ", ".join(files)
    return text[:MAX_TEXT_CHARS]


def missing(conn: sqlite3.Connection, racket_id: str, model: str) -> list[sqlite3.Row]:
    """This racket's commits that have no vector for `model` yet."""
    return conn.execute(
        "SELECT o.sha, o.subject, o.body, o.files FROM old_jobs o "
        "WHERE o.racket_id = ? AND NOT EXISTS (SELECT 1 FROM old_job_vectors v "
        "WHERE v.racket_id = o.racket_id AND v.sha = o.sha AND v.model = ?) "
        "ORDER BY o.committed_at DESC",
        (racket_id, model),
    ).fetchall()


def embed_rows(embedder: Embedder, rows: Iterable[sqlite3.Row]) -> list[tuple[str, list[float]]]:
    """(sha, vector) per row. Network happens here, outside any transaction."""
    rows = list(rows)
    texts = [doc_text(r["subject"], r["body"], json.loads(r["files"])) for r in rows]
    vectors = embedder.embed(texts) if texts else []
    if len(vectors) != len(rows):
        raise EmbedError("embedder returned the wrong number of vectors")
    return [(r["sha"], v) for r, v in zip(rows, vectors, strict=True)]


def store(
    conn: sqlite3.Connection, racket_id: str, model: str, items: Iterable[tuple[str, list[float]]]
) -> int:
    count = 0
    for sha, vector in items:
        conn.execute(
            "INSERT OR REPLACE INTO old_job_vectors (racket_id, sha, model, dim, vector) "
            "VALUES (?, ?, ?, ?, ?)",
            (racket_id, sha, model, len(vector), pack(vector)),
        )
        count += 1
    return count


def search(
    conn: sqlite3.Connection, racket_id: str, query: str, embedder: Embedder, *, limit: int = 50
) -> list[tuple[str, float]]:
    """(sha, cosine) over this racket's vectors for the embedder's model, best first.
    Raises EmbedError if the embedder fails; the caller falls back to lexical."""
    if not query.strip():
        return []
    q = embed_one(embedder, query[:MAX_TEXT_CHARS])
    rows = conn.execute(
        "SELECT sha, dim, vector FROM old_job_vectors WHERE racket_id = ? AND model = ?",
        (racket_id, embedder.model),
    ).fetchall()
    scored = [
        (row["sha"], cosine(q, unpack(row["vector"]))) for row in rows if row["dim"] == len(q)
    ]
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[:limit]
