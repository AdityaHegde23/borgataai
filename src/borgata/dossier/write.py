"""Guarded page writes (§7.4, §8.2.1 `update_page`). Every guard is code, not prompt.

A write is refused (DossierError, with a message the agent can act on) unless:
the page name is a slug inside the wiki and not index/log; kind and summary are given or
parsed; sources are cited; every link stays in the namespace; the page fits the size cap;
and Omertà finds nothing. Code then owns the frontmatter (`updated` = now), keeps
index.md (one sorted line per page) and appends to log.md, and reindexes.
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from borgata.clock import now_iso
from borgata.db import ledger
from borgata.dossier.index import reindex_page
from borgata.dossier.namespace import DossierError, Scanner, check_namespace, ensure_tx
from borgata.dossier.namespace import racket_id_of as _racket_id
from borgata.dossier.namespace import scan as _scan
from borgata.dossier.pages import (
    INDEX,
    LOG,
    SPECIAL,
    approx_tokens,
    extract_links,
    is_kind,
    is_page_name,
    page_path,
    render,
    split_frontmatter,
)
from borgata.dossier.skeleton import INDEX_SEED
from borgata.dossier.vectors import embed_pending
from borgata.embeddings import Embedder

log = structlog.get_logger(__name__)

PAGE_MAX_CHARS = 6_000  # about 1,500 tokens
SUMMARY_MAX_CHARS = 200
SOURCE_MAX_CHARS = 200
MAX_SOURCES = 30

_MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)")
_SAFE_SCHEME = re.compile(r"^(https?:|mailto:|#)", re.IGNORECASE)
_ENTRY = re.compile(r"^\s*[-*]\s+\[\[([^\]|#]+)[^\]]*\]\]\s*(?:—|–|-|:)?\s*(.*?)\s*$")


@dataclass(frozen=True)
class WriteResult:
    page: str
    created: bool
    tokens: int
    sources: tuple[str, ...]
    broken_links: tuple[str, ...]  # links to pages that don't exist yet (lint will flag them)


def write_page(
    conn: sqlite3.Connection,
    namespace: str,
    wiki_dir: Path,
    page: str,
    content: str,
    sources: list[str],
    *,
    scanner: Scanner,
    actor: str,
    kind: str | None = None,
    summary: str | None = None,
    max_chars: int = PAGE_MAX_CHARS,
    embedder: Embedder | None = None,
) -> WriteResult:
    """Write or replace one page after every guard passes; then index.md, log.md, reindex."""
    check_namespace(namespace)
    name = check_writable(page)
    path = _confined(wiki_dir, name)
    meta, body, error = split_frontmatter(content)
    if error:
        raise DossierError(f"{error}; send the body only, or valid frontmatter")
    meta = meta or {}
    cited = _sources(sources, meta.get("sources"))
    line = _summary(summary or meta.get("summary"))
    text = render(
        {
            "kind": _kind(kind or meta.get("kind")),
            "summary": line,
            "sources": list(cited),
            "updated": now_iso(),
        },
        body if body.endswith("\n") else body + "\n",
    )
    links = check_links(body)
    if len(text) > max_chars:
        raise DossierError(
            f"page {name!r} is about {approx_tokens(text)} tokens; the cap is "
            f"{max_chars // 4} ({max_chars} characters). Split it into smaller pages "
            "linked with [[page]] and write each one."
        )
    _scan(scanner, text, f"page {name!r}")

    created = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text)
    update_index(wiki_dir, name, line)
    append_log(wiki_dir, f"write {name} ({len(cited)} sources)")
    with ensure_tx(conn):
        for touched in (name, INDEX, LOG):
            reindex_page(conn, namespace, wiki_dir, touched)
        ledger.write(
            conn,
            actor,
            "dossier_write",
            racket_id=_racket_id(namespace),
            detail={"namespace": namespace, "page": name, "sources": len(cited), "new": created},
        )
    if embedder is not None:  # after the commit: the network call holds no write lock
        embed_pending(conn, namespace, embedder)  # never raises; lexical is already in
    broken = tuple(t for t in links if t not in SPECIAL and not page_path(wiki_dir, t).is_file())
    log.info("dossier_page_written", namespace=namespace, page=name, created=created)
    return WriteResult(name, created, approx_tokens(text), cited, broken)


def check_writable(page: str) -> str:
    name = page.strip().removesuffix(".md")
    if name in SPECIAL:
        raise DossierError(f"{name}.md is kept by code; write the topic page instead")
    if not is_page_name(name):
        raise DossierError(
            f"bad page name {page!r}: use a slug like 'context' or 'modules/auth' "
            "(lowercase letters, digits, - and _, at most one folder, no paths)"
        )
    return name


def check_links(body: str) -> tuple[str, ...]:
    """Every [[link]] must be a page slug here; markdown links may not leave the wiki."""
    links = extract_links(body)
    bad = [t for t in links if t not in SPECIAL and not is_page_name(t)]
    for match in _MD_LINK.finditer(body):
        target = match.group(1)
        if not _SAFE_SCHEME.match(target) and not _relative_inside(target):
            bad.append(target)
    if bad:
        shown = ", ".join(repr(b) for b in bad[:5])
        raise DossierError(
            f"links must stay in this dossier: {shown}. Use [[page]] with a page slug; "
            "no absolute paths, no ../, no other racket."
        )
    return links


def _relative_inside(target: str) -> bool:
    if ":" in target or target.startswith(("/", "~", "\\")) or "\\" in target:
        return False
    return ".." not in target.split("/")


def _confined(wiki_dir: Path, name: str) -> Path:
    path = page_path(wiki_dir, name)
    if path.is_symlink() or not path.resolve().is_relative_to(wiki_dir.resolve()):
        raise DossierError(f"page {name!r} resolves outside the wiki")
    return path


def _kind(value: Any) -> str:
    kind = str(value).strip() if value is not None else ""
    if not kind:
        raise DossierError("kind is required (e.g. module, decision, domain, gotcha, experiment)")
    if not is_kind(kind):
        raise DossierError(f"bad kind {kind!r}: one short lowercase word")
    return kind


def _summary(value: Any) -> str:
    summary = " ".join(str(value).split()) if value is not None else ""
    if not summary:
        raise DossierError("summary is required: one line saying what the page covers")
    if len(summary) > SUMMARY_MAX_CHARS:
        raise DossierError(f"summary is too long; keep it under {SUMMARY_MAX_CHARS} characters")
    return summary


def _sources(given: list[str], parsed: Any) -> tuple[str, ...]:
    """Caller's sources first, then any in the content's frontmatter; at least one."""
    if not given:
        raise DossierError(
            "sources are required: cite what the page rests on "
            "(raw/<file>, commit:<sha>, hit:<id>, sitdown:<id>, ...)"
        )
    extra = [parsed] if isinstance(parsed, str) else parsed if isinstance(parsed, list) else []
    out: dict[str, None] = {}
    for item in [*given, *extra]:
        source = str(item).strip()
        if not source or "\n" in source or len(source) > SOURCE_MAX_CHARS:
            raise DossierError(f"bad source {str(item)[:40]!r}: one short line each")
        if source.startswith("raw/") and not _relative_inside(source):
            raise DossierError(f"bad source {source!r}: raw/ sources are paths inside raw/")
        out.setdefault(source, None)
    if len(out) > MAX_SOURCES:
        raise DossierError(f"too many sources; cite at most {MAX_SOURCES}")
    return tuple(out)


def index_entries(text: str) -> dict[str, str]:
    """Page -> summary for every `- [[page]] — summary` line in index.md."""
    entries: dict[str, str] = {}
    for line in text.splitlines():
        match = _ENTRY.match(line)
        if match:
            entries[match.group(1).strip()] = match.group(2)
    return entries


def update_index(wiki_dir: Path, page: str, summary: str) -> None:
    """Upsert this page's line. Other lines (heading, comments) keep their order on top;
    entries follow, one per page, sorted."""
    path = wiki_dir / "index.md"
    text = path.read_text(errors="replace") if path.is_file() else INDEX_SEED
    kept = [line for line in text.splitlines() if not _ENTRY.match(line)]
    while kept and not kept[-1].strip():
        kept.pop()
    entries = index_entries(text)
    entries[page] = summary
    lines = [f"- [[{p}]] — {s}" if s else f"- [[{p}]]" for p, s in sorted(entries.items())]
    atomic_write(path, "\n".join([*kept, "", *lines]) + "\n")


def append_log(wiki_dir: Path, event: str) -> None:
    """Append `- <iso> <event>` to log.md (created if missing). Never rewrites old lines."""
    path = wiki_dir / "log.md"
    if not path.is_file():
        path.write_text("# Log\n\n")
    lead = "" if _ends_with_newline(path) else "\n"
    with path.open("a") as f:
        f.write(f"{lead}- {now_iso()} {event}\n")


def _ends_with_newline(path: Path) -> bool:
    with path.open("rb") as f:
        if f.seek(0, os.SEEK_END) == 0:
            return True
        f.seek(-1, os.SEEK_END)
        return f.read(1) == b"\n"


def atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
