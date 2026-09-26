"""Find a racket's closest past changes for a job, and word them for the contract (§12).

Hybrid score, when an embedder is given:

    score = 0.6 * lexical + 0.4 * semantic

`lexical` is the racket-local BM25 divided by the best BM25 of this query (so 0..1) and
`semantic` is the cosine similarity clipped to 0..1. Lexical leads because matches on file
paths and identifiers are the most precise sign of "the same kind of change"; the semantic
part catches paraphrases ("ingest" vs "load"). Results below MIN_SCORE are dropped so that an
unrelated query returns nothing rather than k arbitrary commits. Without an embedder, or if
it fails (Ollama down), the score is the normalised lexical score alone (weight 1).

Every query is bound to one racket_id; no result can come from another racket.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

import structlog

from borgata.old_jobs import lexical, semantic
from borgata.old_jobs.semantic import Embedder, EmbedError

log = structlog.get_logger(__name__)

LEXICAL_WEIGHT = 0.6
SEMANTIC_WEIGHT = 0.4
MIN_SCORE = 0.2
MAX_K = 20
_CANDIDATES = 50
_SNIPPET_CHARS = 160
_FILES_IN_CONTRACT = 10

CONTRACT_INTRO = (
    "These past changes are the closest examples. Match their structure, naming and "
    "parameterisation unless the job says otherwise."
)


@dataclass(frozen=True)
class OldJob:
    sha: str
    subject: str
    files: tuple[str, ...]
    score: float
    snippet: str


def search_old_jobs(
    conn: sqlite3.Connection,
    racket_id: str,
    query: str,
    *,
    k: int = 3,
    embedder: Embedder | None = None,
) -> list[OldJob]:
    """The racket's `k` closest past commits to `query`, best first. Never raises on odd
    input; an unindexed racket or a query with no usable words gives []."""
    k = max(1, min(int(k), MAX_K))
    similar = _semantic(conn, racket_id, query, embedder) if embedder is not None else None
    weight = 1.0 if similar is None else LEXICAL_WEIGHT
    scores = {sha: weight * s for sha, s in _normalised_lexical(conn, racket_id, query)}
    for sha, cos in similar or []:
        scores[sha] = scores.get(sha, 0.0) + SEMANTIC_WEIGHT * max(0.0, min(1.0, cos))
    ranked = sorted(
        ((sha, s) for sha, s in scores.items() if s >= MIN_SCORE), key=lambda i: (-i[1], i[0])
    )
    return [job for sha, s in ranked[:k] if (job := _load(conn, racket_id, sha, s)) is not None]


def _normalised_lexical(
    conn: sqlite3.Connection, racket_id: str, query: str
) -> list[tuple[str, float]]:
    hits = lexical.search(conn, racket_id, query, limit=_CANDIDATES)
    if not hits:
        return []
    best = hits[0][1]
    return [(sha, s / best) for sha, s in hits]


def _semantic(
    conn: sqlite3.Connection, racket_id: str, query: str, embedder: Embedder
) -> list[tuple[str, float]] | None:
    """Cosine candidates, or None when the embedder is down (lexical then scores alone)."""
    try:
        return semantic.search(conn, racket_id, query, embedder, limit=_CANDIDATES)
    except EmbedError as exc:
        log.warning("old_jobs_semantic_unavailable", racket=racket_id, error=str(exc))
        return None


def _load(conn: sqlite3.Connection, racket_id: str, sha: str, score: float) -> OldJob | None:
    row = conn.execute(
        "SELECT sha, subject, body, files FROM old_jobs WHERE racket_id = ? AND sha = ?",
        (racket_id, sha),
    ).fetchone()
    if row is None:
        return None
    return OldJob(
        sha=row["sha"],
        subject=row["subject"],
        files=tuple(json.loads(row["files"])),
        score=round(score, 4),
        snippet=_snippet(row["body"]),
    )


def _snippet(body: str) -> str:
    line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    return line if len(line) <= _SNIPPET_CHARS else line[: _SNIPPET_CHARS - 1] + "…"


def format_for_contract(results: list[OldJob]) -> str:
    """The contract's old-jobs section, or "" when there is nothing to show."""
    if not results:
        return ""
    lines = ["## Old jobs", "", CONTRACT_INTRO, ""]
    for job in results:
        lines.append(f"- `{job.sha[:10]}` {job.subject}")
        if job.snippet:
            lines.append(f"  {job.snippet}")
        if job.files:
            shown = ", ".join(f"`{f}`" for f in job.files[:_FILES_IN_CONTRACT])
            more = len(job.files) - _FILES_IN_CONTRACT
            lines.append(f"  files: {shown}" + (f" (+{more} more)" if more > 0 else ""))
    return "\n".join(lines) + "\n"
