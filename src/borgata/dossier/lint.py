"""Dossier lint: code-only checks over the wiki files (§7.4).

Findings become a task for the Consigliere (fix contradictions, refresh stale claims).
The latest run is stored as JSON in `family` under `dossier_lint:<racket_id|underboss>`,
where the Books read it, with a ledger row and a log.md line.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

import structlog

from borgata.clock import now_iso
from borgata.db import ledger
from borgata.dossier import store
from borgata.dossier.index import reindex_page
from borgata.dossier.namespace import (
    DossierError,
    check_namespace,
    ensure_tx,
    lint_family_key,
    racket_id_of,
)
from borgata.dossier.pages import (
    INDEX,
    LOG,
    SPECIAL,
    Page,
    frontmatter_problems,
    is_page_name,
    parse_iso,
    read_pages,
)
from borgata.dossier.raw import resolve_raw
from borgata.dossier.write import PAGE_MAX_CHARS, append_log, index_entries

log = structlog.get_logger(__name__)

KINDS = (
    "broken_link",
    "orphan",
    "frontmatter",
    "oversized",
    "stale",
    "missing_source",
    "index_missing_page",
)


@dataclass(frozen=True)
class Finding:
    kind: str  # one of KINDS
    page: str
    message: str


def find_problems(dossier_dir: Path, *, max_chars: int = PAGE_MAX_CHARS) -> list[Finding]:
    """Every finding for the wiki under `dossier_dir`, sorted. Reads files only."""
    pages = read_pages(dossier_dir / "wiki")
    findings: list[Finding] = []
    for page in pages.values():
        findings += _page_findings(page, pages, dossier_dir, max_chars)
    findings += _orphans(pages)
    findings += _index_findings(pages)
    return sorted(findings, key=lambda f: (f.kind, f.page, f.message))


def lint(
    conn: sqlite3.Connection,
    namespace: str,
    dossier_dir: Path,
    *,
    actor: str = "underboss",
    max_chars: int = PAGE_MAX_CHARS,
) -> list[Finding]:
    """Run every check, store the findings in `family`, ledger it and log it."""
    check_namespace(namespace)
    store.bind(conn, dossier_dir, namespace)
    findings = find_problems(dossier_dir, max_chars=max_chars)
    counts = dict(sorted(Counter(f.kind for f in findings).items()))
    state = {
        "namespace": namespace,
        "at": now_iso(),
        "counts": counts,
        "findings": [asdict(f) for f in findings],
    }
    wiki = dossier_dir / "wiki"
    if wiki.is_dir():
        append_log(wiki, f"lint ({len(findings)} findings)")
    with ensure_tx(conn):
        conn.execute(
            "INSERT INTO family (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (lint_family_key(namespace), json.dumps(state, sort_keys=True)),
        )
        if wiki.is_dir():
            reindex_page(conn, namespace, wiki, LOG)
        ledger.write(
            conn,
            actor,
            "dossier_lint",
            racket_id=racket_id_of(namespace),
            detail={"namespace": namespace, "findings": len(findings), "counts": counts},
        )
    log.info("dossier_linted", namespace=namespace, findings=len(findings))
    return findings


def latest_findings(conn: sqlite3.Connection, namespace: str) -> dict[str, object] | None:
    """The stored result of the last lint run, as written by `lint`."""
    row = conn.execute(
        "SELECT value FROM family WHERE key = ?", (lint_family_key(namespace),)
    ).fetchone()
    return json.loads(row["value"]) if row else None


def _page_findings(
    page: Page, pages: dict[str, Page], dossier_dir: Path, max_chars: int
) -> list[Finding]:
    out: list[Finding] = []
    if page.name != INDEX:  # index.md's dangling lines are reported as index_missing_page
        for target in page.links:
            if target in pages or target in SPECIAL:
                continue
            why = "no such page" if is_page_name(target) else "not a page name in this dossier"
            out.append(Finding("broken_link", page.name, f"[[{target}]]: {why}"))
    if page.special:
        return out
    problems = frontmatter_problems(page)
    if problems:
        out.append(Finding("frontmatter", page.name, "; ".join(problems)))
    if len(page.text) > max_chars:
        out.append(
            Finding(
                "oversized",
                page.name,
                f"about {page.tokens} tokens (cap {max_chars // 4}); split it",
            )
        )
    return out + _source_findings(page, dossier_dir)


def _source_findings(page: Page, dossier_dir: Path) -> list[Finding]:
    out: list[Finding] = []
    updated = parse_iso(page.updated)
    for source in page.sources:
        if not source.startswith("raw/"):
            continue
        try:
            path = resolve_raw(dossier_dir, source)
        except DossierError:
            out.append(Finding("missing_source", page.name, f"{source} is not in raw/"))
            continue
        if updated is not None and path.stat().st_mtime > updated.timestamp():
            out.append(Finding("stale", page.name, f"{source} changed after the page was updated"))
    return out


def _orphans(pages: dict[str, Page]) -> list[Finding]:
    inbound = {t for p in pages.values() for t in p.links if t != p.name}
    return [
        Finding("orphan", name, "no page links here and index.md doesn't list it")
        for name, page in pages.items()
        if not page.special and name not in inbound
    ]


def _index_findings(pages: dict[str, Page]) -> list[Finding]:
    index = pages.get(INDEX)
    if index is None:
        return []
    return [
        Finding("index_missing_page", name, "index.md lists a page that doesn't exist")
        for name in index_entries(index.text)
        if name not in pages
    ]
