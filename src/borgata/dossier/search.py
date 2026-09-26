"""Querying the dossier: BM25 or hybrid search, link walks, capped page reads (§7.4).

Agents navigate instead of loading everything: index.md -> search -> read_page ->
neighbors. Every query is filtered to one namespace.

Hybrid search (Phase 7), when an embedder is given, mirrors old jobs (§12, D-019):

    score = 0.6 * lexical + 0.4 * semantic

`lexical` is the page's BM25 divided by the best BM25 of this query (0..1), `semantic` the
cosine similarity to the page's vector clipped to 0..1. Candidates are the union of the top
lexical and top semantic pages of this namespace; results under MIN_SCORE are dropped. The
lexical part leads because exact names and terms are the most precise signal; the semantic
part finds paraphrases ("sign-in" for "authentication"). Without an embedder, or if it fails,
search is plain BM25 exactly as before.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import structlog

from borgata.dossier import vectors
from borgata.dossier.namespace import DossierError, check_namespace
from borgata.dossier.pages import LOG, SPECIAL, is_page_name, link_target, page_path
from borgata.embeddings import Embedder

log = structlog.get_logger(__name__)

READ_MAX_CHARS = 12_000
MAX_TERMS = 16
MAX_LIMIT = 50
LEXICAL_WEIGHT = 0.6
SEMANTIC_WEIGHT = 0.4
MIN_SCORE = 0.2
CANDIDATES = 50
_SNIPPET_CHARS = 160

_TERM = re.compile(r"\w+\*?", re.UNICODE)


@dataclass(frozen=True)
class SearchHit:
    page: str
    title: str
    summary: str | None
    snippet: str
    # Without an embedder: BM25, lower is better. With one: hybrid 0..1, higher is better.
    # Hits are always returned best first.
    score: float


@dataclass(frozen=True)
class Neighbors:
    page: str
    links: list[str]  # pages this one links to
    backlinks: list[str]  # pages that link here
    missing: list[str]  # links with no page (broken)


@dataclass(frozen=True)
class PageText:
    page: str
    text: str
    chars: int  # full size on disk
    truncated: bool


def fts_query(query: str, *, any_term: bool = False) -> str | None:
    """User text -> a safe FTS5 query: quoted terms, optional trailing `*`, AND or OR.

    Operators, quotes, parentheses and column filters in the input are treated as text,
    so odd input never raises. Returns None when there is nothing to search for.
    """
    terms: list[str] = []
    for match in _TERM.finditer(query):
        word = match.group(0)
        prefix = word.endswith("*")
        word = word.rstrip("*")
        if word:
            terms.append(f'"{word}"' + ("*" if prefix else ""))
        if len(terms) == MAX_TERMS:
            break
    if not terms:
        return None
    return (" OR " if any_term else " ").join(terms)


def search(
    conn: sqlite3.Connection,
    namespace: str,
    query: str,
    limit: int = 8,
    *,
    embedder: Embedder | None = None,
) -> list[SearchHit]:
    """Pages for `query`, best first, with short snippets.

    Lexical: BM25 (title weighted over body); all terms must match, and if nothing does,
    any term may. With an embedder: hybrid (see the module doc). index.md and log.md are
    never results (the index is read whole at muster). Never raises on odd queries.
    """
    check_namespace(namespace)
    limit = max(1, min(limit, MAX_LIMIT))
    if embedder is not None:
        hybrid = _hybrid(conn, namespace, query, limit, embedder)
        if hybrid is not None:
            return hybrid
    return _lexical(conn, namespace, query, limit)


def _lexical(conn: sqlite3.Connection, namespace: str, query: str, limit: int) -> list[SearchHit]:
    for any_term in (False, True):
        match = fts_query(query, any_term=any_term)
        if match is None:
            return []
        hits = _run(conn, namespace, match, limit)
        if hits:
            return hits
    return []


def _run(conn: sqlite3.Connection, namespace: str, match: str, limit: int) -> list[SearchHit]:
    try:
        rows = conn.execute(
            """
            SELECT f.page, f.title, p.summary,
                   snippet(dossier_fts, 3, '[', ']', '…', 12) AS snip,
                   bm25(dossier_fts, 0.0, 0.0, 5.0, 1.0) AS score
            FROM dossier_fts AS f
            LEFT JOIN dossier_pages AS p ON p.namespace = f.namespace AND p.page = f.page
            WHERE dossier_fts MATCH ? AND f.namespace = ?
            ORDER BY score, f.page
            LIMIT ?
            """,
            (match, namespace, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []  # belt and braces: fts_query should never produce invalid syntax
    return [SearchHit(r["page"], r["title"], r["summary"], r["snip"], r["score"]) for r in rows]


def combine(
    lexical: list[tuple[str, float]], semantic: list[tuple[str, float]]
) -> list[tuple[str, float]]:
    """Hybrid scores from (page, bm25) and (page, cosine) candidates, best first, with
    results under MIN_SCORE dropped. BM25 here is FTS5's: negative, lower is better."""
    scores: dict[str, float] = {}
    best = min((s for _, s in lexical), default=0.0)
    for page, bm25 in lexical:
        norm = bm25 / best if best < 0 else 1.0
        scores[page] = LEXICAL_WEIGHT * max(0.0, min(1.0, norm))
    for page, cos in semantic:
        scores[page] = scores.get(page, 0.0) + SEMANTIC_WEIGHT * max(0.0, min(1.0, cos))
    kept = [(page, s) for page, s in scores.items() if s >= MIN_SCORE]
    return sorted(kept, key=lambda item: (-item[1], item[0]))


def _hybrid(
    conn: sqlite3.Connection, namespace: str, query: str, limit: int, embedder: Embedder
) -> list[SearchHit] | None:
    """Hybrid hits, or None when the embedder fails (the caller then goes lexical)."""
    try:
        similar = vectors.similar(conn, namespace, query, embedder, limit=CANDIDATES)
    except Exception as exc:  # Ollama down or a bad answer: lexical still works
        log.warning("dossier_semantic_unavailable", namespace=namespace, error=str(exc)[:200])
        return None
    lexical = {hit.page: hit for hit in _lexical(conn, namespace, query, CANDIDATES)}
    ranked = combine([(p, h.score) for p, h in lexical.items()], similar)[:limit]
    hits: list[SearchHit] = []
    for page, score in ranked:
        hit = lexical.get(page) or _semantic_hit(conn, namespace, page)
        if hit is not None:
            hits.append(SearchHit(hit.page, hit.title, hit.summary, hit.snippet, round(score, 4)))
    return hits


def _semantic_hit(conn: sqlite3.Connection, namespace: str, page: str) -> SearchHit | None:
    """A hit for a page found by meaning only: its summary or opening line as the snippet."""
    row = conn.execute(
        "SELECT p.page, p.title, p.summary, f.body FROM dossier_pages p "
        "JOIN dossier_fts f ON f.namespace = p.namespace AND f.page = p.page "
        "WHERE p.namespace = ? AND p.page = ?",
        (namespace, page),
    ).fetchone()
    if row is None:
        return None
    return SearchHit(row["page"], row["title"], row["summary"], _opening(row["body"]), 0.0)


def _opening(body: str) -> str:
    line = next(
        (ln.strip() for ln in body.splitlines() if ln.strip() and not ln.startswith("#")), ""
    )
    return line if len(line) <= _SNIPPET_CHARS else line[: _SNIPPET_CHARS - 1] + "…"


def neighbors(conn: sqlite3.Connection, namespace: str, page: str) -> Neighbors:
    """Links out of `page`, backlinks into it, and which links are broken."""
    check_namespace(namespace)
    page = check_readable(page)
    links = _column(conn, _LINKS, namespace, page)
    back = _column(conn, _BACKLINKS, namespace, page)
    existing = set(_column(conn, _EXISTING, namespace, page))
    return Neighbors(page, links, back, [d for d in links if d not in existing])


_LINKS = "SELECT dst FROM dossier_links WHERE namespace = ? AND src = ? ORDER BY dst"
_BACKLINKS = "SELECT src FROM dossier_links WHERE namespace = ? AND dst = ? ORDER BY src"
_EXISTING = (
    "SELECT p.page FROM dossier_pages p JOIN dossier_links l "
    "ON l.namespace = p.namespace AND l.dst = p.page WHERE p.namespace = ? AND l.src = ?"
)


def _column(conn: sqlite3.Connection, sql: str, namespace: str, page: str) -> list[str]:
    return [r[0] for r in conn.execute(sql, (namespace, page))]


def read_page(wiki_dir: Path, page: str, *, max_chars: int = READ_MAX_CHARS) -> PageText:
    """A page's markdown, capped. For log.md the tail is kept, since it is append-only."""
    page = check_readable(page)
    path = page_path(wiki_dir, page)
    if path.is_symlink() or not path.is_file():
        raise DossierError(f"no page {page!r}; search the dossier or read the index")
    text = path.read_text(errors="replace")
    if len(text) <= max_chars:
        return PageText(page, text, len(text), False)
    if page == LOG:
        return PageText(page, "…\n" + text[-max_chars:], len(text), True)
    return PageText(page, text[:max_chars] + "\n…[truncated]", len(text), True)


def check_readable(page: str) -> str:
    """Normalize a page reference (`[[x]]`, `x.md`) and refuse anything outside the wiki."""
    name = link_target(page.strip().removeprefix("[[").removesuffix("]]"))
    if name in SPECIAL or is_page_name(name):
        return name
    raise DossierError(
        f"bad page name {page!r}: use a slug like 'context' or 'modules/auth' "
        "(lowercase, at most one folder, no paths)"
    )
