"""Local reviews (the `local` front): Don reads the job branch's diff in the Books and merges
it into the base branch himself, or sends it back with feedback. Agents never merge."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from borgata.books.actions import BooksError
from borgata.local_urls import parse_local_url

DIFF_CAP = 200_000


@dataclass
class Review:
    repo: Path
    branch: str
    base: str
    stat: str
    diff: str
    commits: list[str]
    truncated: bool


def _git(repo: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        errors="replace",
    )


def load(pr_url: str) -> Review:
    repo, branch, base = parse_local_url(pr_url)
    if not (repo / ".git").exists():
        raise BooksError("the racket repo isn't there any more")
    diff = _git(repo, "diff", "--no-color", f"{base}...{branch}").stdout
    return Review(
        repo=repo,
        branch=branch,
        base=base,
        stat=_git(repo, "diff", "--stat", "--no-color", f"{base}...{branch}").stdout,
        diff=diff[:DIFF_CAP],
        commits=_git(
            repo, "log", "--oneline", "--no-color", f"{base}..{branch}"
        ).stdout.splitlines(),
        truncated=len(diff) > DIFF_CAP,
    )


def merge(pr_url: str) -> str:
    """Merge the job branch into its base in Don's own checkout. Refuses unless the base is
    checked out and the working tree is clean, so Don's own work is never touched."""
    repo, branch, base = parse_local_url(pr_url)
    current = _git(repo, "branch", "--show-current").stdout.strip()
    if current != base:
        raise BooksError(f"check out {base!r} in {repo} first (it's on {current or 'no branch'})")
    if _git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise BooksError(f"{repo} has uncommitted changes; commit or stash them first")
    out = _git(repo, "merge", "--no-ff", "--no-edit", "-m", f"Merge {branch} (Borgata job)", branch)
    if out.returncode != 0:
        _git(repo, "merge", "--abort")
        raise BooksError(f"merge failed (conflicts?): {out.stdout[-300:]}{out.stderr[-300:]}")
    return _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
