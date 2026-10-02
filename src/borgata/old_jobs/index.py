"""Build a racket's old-jobs index from `git log` of its base branch (§12).

Incremental: `old_jobs_state` remembers the last indexed base-branch commit, and each run
reads only the commits after it. Merge commits are skipped. When the racket sets
`old_jobs.sources`, only commits touching those paths are indexed, and only those paths are
recorded as their files; changing `sources` rebuilds the racket's index.

At most `max_commits` (newest first) are read per run. The index only ever holds the racket's
own commits: every row carries its racket_id, and nothing here reads another racket.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog

from borgata.clock import now_iso
from borgata.db import ledger
from borgata.db.tx import transaction
from borgata.dossier import store
from borgata.models import Racket
from borgata.old_jobs import lexical, semantic
from borgata.old_jobs.semantic import Embedder

log = structlog.get_logger(__name__)

_RS, _US = "\x1e", "\x1f"
_FORMAT = f"--format={_RS}%H{_US}%ct{_US}%s{_US}%b{_US}"
_GIT_TIMEOUT_S = 120


class OldJobsError(Exception):
    pass


@dataclass(frozen=True)
class Commit:
    sha: str
    committed_at: str
    subject: str
    body: str
    files: tuple[str, ...]
    insertions: int
    deletions: int


@dataclass(frozen=True)
class IndexReport:
    racket_id: str
    added: int
    embedded: int
    rebuilt: bool
    last_sha: str


def sources_of(racket: Racket) -> list[str]:
    """The racket's `old_jobs.sources` (paths relative to its root); empty means all."""
    old_jobs: dict[str, Any] = racket.settings.get("old_jobs") or {}
    return list(old_jobs.get("sources") or [])


def index_racket(
    conn: sqlite3.Connection,
    racket: Racket,
    *,
    embedder: Embedder | None = None,
    max_commits: int = 2000,
    actor: str = "don",
) -> IndexReport:
    """Index new base-branch commits; with an embedder, also embed every commit that has no
    vector for its model yet. Git and the embedder run outside transactions."""
    store.bind_racket(conn, racket)  # the index lives in the racket's own .borgata/
    sources = sources_of(racket)
    head = _resolve_base(racket)
    state = conn.execute(
        "SELECT last_sha, sources FROM old_jobs_state WHERE racket_id = ?", (racket.id,)
    ).fetchone()
    rebuild = state is not None and json.loads(state["sources"]) != sources
    since = None if state is None or rebuild else state["last_sha"]
    if since is not None and not _is_ancestor(racket, since, head):
        since = None  # history was rewritten; rescan, known commits are skipped
    commits = [] if since == head else _log(racket, since, head, sources, max_commits)

    with transaction(conn):
        if rebuild:
            _clear(conn, racket.id)
        added = sum(_insert(conn, racket.id, c) for c in commits)
        conn.execute(
            "INSERT INTO old_jobs_state (racket_id, last_sha, sources, indexed_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (racket_id) DO UPDATE SET "
            "last_sha = excluded.last_sha, sources = excluded.sources, "
            "indexed_at = excluded.indexed_at",
            (racket.id, head, json.dumps(sources), now_iso()),
        )
        ledger.write(
            conn,
            actor,
            "old_jobs_indexed",
            racket_id=racket.id,
            detail={"added": added, "rebuilt": rebuild, "last_sha": head, "sources": sources},
        )

    embedded = _embed(conn, racket.id, embedder, actor) if embedder is not None else 0
    log.info("old_jobs_indexed", racket=racket.id, added=added, embedded=embedded)
    return IndexReport(racket.id, added, embedded, rebuild, head)


def _embed(conn: sqlite3.Connection, racket_id: str, embedder: Embedder, actor: str) -> int:
    items = semantic.embed_rows(embedder, semantic.missing(conn, racket_id, embedder.model))
    if not items:
        return 0
    with transaction(conn):
        count = semantic.store(conn, racket_id, embedder.model, items)
        ledger.write(
            conn,
            actor,
            "old_jobs_embedded",
            racket_id=racket_id,
            detail={"embedded": count, "model": embedder.model},
        )
    return count


def _insert(conn: sqlite3.Connection, racket_id: str, c: Commit) -> int:
    cur = conn.execute(
        "INSERT OR IGNORE INTO old_jobs (racket_id, sha, subject, body, files, insertions, "
        "deletions, doc_len, committed_at, indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            racket_id,
            c.sha,
            c.subject,
            c.body,
            json.dumps(list(c.files)),
            c.insertions,
            c.deletions,
            len(lexical.doc_tokens(c.subject, c.body, c.files)),
            c.committed_at,
            now_iso(),
        ),
    )
    if cur.rowcount != 1:
        return 0
    conn.execute(
        "INSERT INTO old_jobs_fts (racket_id, sha, subject, body, files) VALUES (?, ?, ?, ?, ?)",
        (racket_id, c.sha, c.subject, c.body, " ".join(c.files)),
    )
    return 1


def _clear(conn: sqlite3.Connection, racket_id: str) -> None:
    conn.execute("DELETE FROM old_job_vectors WHERE racket_id = ?", (racket_id,))
    conn.execute("DELETE FROM old_jobs_fts WHERE racket_id = ?", (racket_id,))
    conn.execute("DELETE FROM old_jobs WHERE racket_id = ?", (racket_id,))


# --- git ---------------------------------------------------------------------------------


def _git(racket: Racket, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(racket.racket_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OldJobsError(f"git failed for racket {racket.id!r}: {exc}") from exc


def _resolve_base(racket: Racket) -> str:
    git_settings: dict[str, Any] = racket.settings.get("git") or {}
    base = git_settings.get("base_branch")
    if not base:
        raise OldJobsError(f"racket {racket.id!r} has no git.base_branch")
    for ref in (base, f"origin/{base}"):
        out = _git(
            racket, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    raise OldJobsError(f"base branch {base!r} not found in racket {racket.id!r}")


def _is_ancestor(racket: Racket, sha: str, head: str) -> bool:
    return _git(racket, "merge-base", "--is-ancestor", sha, head).returncode == 0


def _log(
    racket: Racket, since: str | None, head: str, sources: list[str], max_commits: int
) -> list[Commit]:
    rev = f"{since}..{head}" if since else head
    args = ["log", "--no-merges", "--no-renames", "--numstat", _FORMAT, "-n", str(max_commits)]
    args += [rev, "--", *sources] if sources else [rev]
    out = _git(racket, *args)
    if out.returncode != 0:
        raise OldJobsError(f"git log failed for racket {racket.id!r}: {out.stderr.strip()}")
    return parse_log(out.stdout)


def parse_log(text: str) -> list[Commit]:
    """Parse `git log --numstat` output in `_FORMAT`."""
    commits: list[Commit] = []
    for chunk in text.split(_RS)[1:]:
        parts = chunk.split(_US, 4)
        if len(parts) != 5:
            continue
        sha, ct, subject, body, numstat = parts
        files: list[str] = []
        ins = dels = 0
        for line in numstat.splitlines():
            cols = line.split("\t", 2)
            if len(cols) != 3:
                continue
            files.append(cols[2])
            ins += int(cols[0]) if cols[0].isdigit() else 0  # "-" for binary files
            dels += int(cols[1]) if cols[1].isdigit() else 0
        commits.append(
            Commit(sha, _utc(ct), subject.strip(), body.strip(), tuple(files), ins, dels)
        )
    return commits


def _utc(epoch: str) -> str:
    try:
        moment = datetime.fromtimestamp(int(epoch), UTC)
    except ValueError:
        return now_iso()
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
