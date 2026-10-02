"""Borgata's own merge into a racket's work branch (D-042). Deterministic code, no LLM.

Runs only when `branches.why_wait` says it may: "Wait for me to merge" is off, the target
is a work branch (never the base branch, `main` or `master`), the racket is local, the job
isn't critical, and vetting passed on the branch HEAD (the caller checks that). The merge
happens in a throwaway worktree, so Don's checkout is never touched; if the work branch is
checked out somewhere, or the merge conflicts, it stops and the job waits for Don.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

import structlog

from borgata import branches, gitident
from borgata.clock import now_iso
from borgata.db import ledger, whispers
from borgata.db.tx import transaction
from borgata.models import Job, Racket

log = structlog.get_logger(__name__)
ACTOR = "borgata:auto-merge"
FALLBACK = {
    "GIT_AUTHOR_NAME": "Borgata",
    "GIT_AUTHOR_EMAIL": "borgata@localhost",
    "GIT_COMMITTER_NAME": "Borgata",
    "GIT_COMMITTER_EMAIL": "borgata@localhost",
}


@dataclass(frozen=True)
class Outcome:
    merged: bool
    detail: str  # the merge commit, or why it waits for Don


def try_merge(
    conn: sqlite3.Connection,
    racket: Racket,
    job: Job,
    *,
    branch: str,
    target: str,
    turf_root: Path,
) -> Outcome:
    if (reason := branches.why_wait(racket, job, target)) is not None:
        return Outcome(False, reason)
    repo = racket.racket_path
    if (where := _checked_out(repo, target)) is not None:
        return Outcome(False, f"{target!r} is checked out in {where}; merge it there")
    try:
        identity = gitident.identity_env(racket) or FALLBACK
    except gitident.IdentityError:
        identity = FALLBACK
    scratch = turf_root / racket.id / f"_merge-{job.id}"
    _drop(repo, scratch)
    scratch.parent.mkdir(parents=True, exist_ok=True)
    try:
        add = _git(repo, "worktree", "add", str(scratch), target)
        if add.returncode != 0:
            return Outcome(False, f"couldn't check out {target!r}: {add.stderr.strip()[-200:]}")
        out = _git(
            scratch,
            "merge",
            "--no-ff",
            "--no-edit",
            "-m",
            f"Merge {branch} into {target} (Borgata auto-merge, {job.id})",
            branch,
            env=identity,
        )
        if out.returncode != 0:
            _git(scratch, "merge", "--abort")
            return Outcome(False, f"it conflicts with {target!r}; merge it by hand")
        sha = _git(scratch, "rev-parse", "--short", "HEAD").stdout.strip()
    finally:
        _drop(repo, scratch)
    with transaction(conn):
        conn.execute(
            "UPDATE jobs SET status = 'done', done_at = ?, updated_at = ? WHERE id = ?",
            (now_iso(), now_iso(), job.id),
        )
        conn.execute("UPDATE rackets SET last_progress_at = ? WHERE id = ?", (now_iso(), racket.id))
        ledger.write(
            conn,
            ACTOR,
            "pr_merged",
            racket_id=racket.id,
            job_id=job.id,
            detail={"by": "borgata", "auto": True, "into": target, "commit": sha},
        )
        whispers.add(conn, "pr_merged", racket_id=racket.id, job_id=job.id)
    log.info("auto_merged", racket=racket.id, job=job.id, into=target, commit=sha)
    return Outcome(True, sha)


def _checked_out(repo: Path, branch: str) -> str | None:
    out = _git(repo, "worktree", "list", "--porcelain").stdout
    path = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def _drop(repo: Path, scratch: Path) -> None:
    if scratch.exists():
        _git(repo, "worktree", "remove", "--force", str(scratch))
        shutil.rmtree(scratch, ignore_errors=True)
    _git(repo, "worktree", "prune")


def _git(
    cwd: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
    )
