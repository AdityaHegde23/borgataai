"""Semantic old-jobs search (v2): embeddings in SQLite, brute-force cosine in Python (§12).

Vectors are float32 BLOBs in `old_job_vectors`, keyed by racket, commit and embedding model.
A racket holds at most a few thousand commits, so scanning its own vectors is fast enough and
needs no extension (the spec's sqlite-vec is replaced by this; the index stays per racket).

Embeddings come from Ollama on this machine (`nomic-embed-text`), so no racket text leaves it.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import urllib.error
import urllib.request
from array import array
from collections.abc import Iterable, Sequence
from typing import Protocol, runtime_checkable

from borgata.old_jobs.lexical import tokenize

MAX_TEXT_CHARS = 2000
BATCH = 32


class EmbedError(Exception):
    pass


@runtime_checkable
class Embedder(Protocol):
    """Turns texts into vectors. `model` names the vector space; vectors of different
    models are never compared."""

    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    """Ollama's `POST /api/embed`, local only."""

    def __init__(
        self,
        url: str = "http://localhost:11434",
        model: str = "nomic-embed-text",
        *,
        timeout_s: float = 120.0,
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            out.extend(self._post(texts[start : start + BATCH]))
        return out

    def _post(self, texts: list[str]) -> list[list[float]]:
        payload = json.dumps({"model": self.model, "input": texts}).encode()
        request = urllib.request.Request(
            f"{self.url}/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                body = json.loads(response.read())
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise EmbedError(f"ollama embed failed: {exc}") from exc
        vectors = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbedError("ollama embed returned an unexpected response")
        return [[float(x) for x in v] for v in vectors]


class FakeEmbedder:
    """Deterministic bag-of-words hashing embedder for tests: texts sharing words get close
    vectors. No network, no model."""

    def __init__(self, dim: int = 64, model: str = "fake-hash") -> None:
        self.dim = dim
        self.model = model
        self.calls = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for token in tokenize(text):
            h = hashlib.blake2b(token.encode(), digest_size=8).digest()
            index = int.from_bytes(h[:4], "little") % self.dim
            v[index] += 1.0 if h[4] & 1 else -1.0
        return v


def doc_text(subject: str, body: str, files: Sequence[str]) -> str:
    """What gets embedded for one commit: message and the files it touched."""
    text = subject
    if body:
        text += "\n\n" + body
    if files:
        text += "\n\nFiles: " + ", ".join(files)
    return text[:MAX_TEXT_CHARS]


def pack(vector: Sequence[float]) -> bytes:
    """float32 little-endian (array's native order on every Mac Borgata runs on)."""
    return array("f", vector).tobytes()


def unpack(blob: bytes) -> array[float]:
    a = array("f")
    a.frombytes(blob)
    return a


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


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
    vectors = embedder.embed([query[:MAX_TEXT_CHARS]])
    if len(vectors) != 1:
        raise EmbedError("embedder returned the wrong number of vectors")
    q = vectors[0]
    rows = conn.execute(
        "SELECT sha, dim, vector FROM old_job_vectors WHERE racket_id = ? AND model = ?",
        (racket_id, embedder.model),
    ).fetchall()
    scored = [
        (row["sha"], cosine(q, unpack(row["vector"]))) for row in rows if row["dim"] == len(q)
    ]
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[:limit]
