"""Lexical old-jobs search (v1): FTS5 finds candidates, BM25 ranks them per racket (§12).

fts5's own bm25() uses statistics over the whole table, i.e. every racket's commits. To keep
rackets isolated even in their scores, document counts, document frequencies and average
length are computed here from the racket's own rows only; FTS5 is used as the matcher.

Queries are reduced to plain word tokens and quoted before they reach MATCH, so no user
input is ever parsed as FTS syntax, and odd input yields no results rather than an error.
"""

from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Iterable

K1 = 1.2
B = 0.75
SUBJECT_WEIGHT = 2  # a subject word counts as this many body words
MAX_QUERY_TERMS = 32
MAX_QUERY_CHARS = 2000
MAX_CANDIDATES = 5000

# Words that carry no signal in job titles and commit messages.
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "or",
        "so",
        "that",
        "the",
        "this",
        "to",
        "with",
        "we",
        "you",
        "our",
        "should",
        "must",
        "can",
        "will",
        "please",
    ]
)
# Like fts5's unicode61 tokenizer: runs of letters and digits; `_`, `/`, `.`, `-` separate.
_WORD = re.compile(r"[^\W_]+")


def tokenize(text: str) -> list[str]:
    """Lower-case word tokens with diacritics removed, as the FTS5 index sees them."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return _WORD.findall(folded)


def doc_tokens(subject: str, body: str, files: Iterable[str]) -> list[str]:
    """The tokens BM25 scores a commit on; the subject is weighted."""
    return tokenize(subject) * SUBJECT_WEIGHT + tokenize(body) + tokenize(" ".join(files))


def query_terms(query: str) -> list[str]:
    """Distinct meaningful terms of a free-text query, in order, capped."""
    terms = [t for t in tokenize(query[:MAX_QUERY_CHARS]) if t not in _STOPWORDS and len(t) > 1]
    return list(dict.fromkeys(terms))[:MAX_QUERY_TERMS]


def _match(terms: Iterable[str]) -> str:
    # Tokens are [^\W_]+ only, so quoting them is enough to make them literal.
    return " OR ".join(f'"{t}"' for t in terms)


def search(
    conn: sqlite3.Connection, racket_id: str, query: str, *, limit: int = 50
) -> list[tuple[str, float]]:
    """(sha, bm25) for this racket's commits matching the query, best first. Never raises
    on odd input: a query with no usable words, or any FTS error, gives []."""
    terms = query_terms(query)
    if not terms:
        return []
    try:
        return _rank(conn, racket_id, terms, limit)
    except sqlite3.OperationalError:
        return []


def _rank(
    conn: sqlite3.Connection, racket_id: str, terms: list[str], limit: int
) -> list[tuple[str, float]]:
    n, avgdl = conn.execute(
        "SELECT COUNT(*), AVG(doc_len) FROM old_jobs WHERE racket_id = ?", (racket_id,)
    ).fetchone()
    if not n:
        return []
    avgdl = float(avgdl or 1.0) or 1.0
    idf = {t: _idf(n, _df(conn, racket_id, t)) for t in terms}
    rows = conn.execute(
        "SELECT f.sha, f.subject, f.body, f.files, o.doc_len FROM old_jobs_fts f "
        "JOIN old_jobs o ON o.racket_id = f.racket_id AND o.sha = f.sha "
        "WHERE old_jobs_fts MATCH ? AND f.racket_id = ? LIMIT ?",
        (_match(terms), racket_id, MAX_CANDIDATES),
    ).fetchall()
    scored: list[tuple[str, float]] = []
    for sha, subject, body, files, doc_len in rows:
        tf = Counter(doc_tokens(subject, body, files.split()))
        norm = K1 * (1 - B + B * (doc_len or 1) / avgdl)
        score = sum(idf[t] * tf[t] * (K1 + 1) / (tf[t] + norm) for t in terms if tf[t])
        if score > 0:
            scored.append((sha, score))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[:limit]


def _df(conn: sqlite3.Connection, racket_id: str, term: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM old_jobs_fts WHERE old_jobs_fts MATCH ? AND racket_id = ?",
        (_match([term]), racket_id),
    ).fetchone()
    return int(row[0])


def _idf(n: int, df: int) -> float:
    return math.log(1 + (n - df + 0.5) / (df + 0.5))
