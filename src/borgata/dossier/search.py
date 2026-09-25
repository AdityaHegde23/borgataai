"""Querying the dossier: BM25 search, link walks, capped page reads (§7.4).

Agents navigate instead of loading everything: index.md -> search -> read_page ->
neighbors. Every query is filtered to one namespace.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from borgata.dossier.namespace import DossierError, check_namespace
from borgata.dossier.pages import LOG, SPECIAL, is_page_name, link_target, page_path

READ_MAX_CHARS = 12_000
MAX_TERMS = 16

_TERM = re.compile(r"\w+\*?", re.UNICODE)


@dataclass(frozen=True)
class SearchHit:
    page: str
    title: str
    summary: str | None
    snippet: str
    score: float  # BM25: lower is better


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


def search(conn: sqlite3.Connection, namespace: str, query: str, limit: int = 8) -> list[SearchHit]:
    """BM25-ranked pages (title weighted over body) with short snippets.

    All terms must match; if nothing does, any term may. index.md and log.md are not in
    the full-text index (the index is read whole at muster).
    """
    check_namespace(namespace)
    limit = max(1, min(limit, 50))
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
