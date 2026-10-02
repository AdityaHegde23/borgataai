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


def blockers(pr_url: str) -> list[str]:
    """Why a merge can't run right now, in Don's words (empty: it can). Shown on the review
    page before he clicks, so Merge never just fails."""
    repo, _branch, base = parse_local_url(pr_url)
    out: list[str] = []
    current = _git(repo, "branch", "--show-current").stdout.strip()
    if current != base:
        out.append(
            f"Your checkout is on {current or 'no branch'!r}, not {base!r}. "
            f"Run: git -C '{repo}' checkout {base}"
        )
    dirty = _git(repo, "status", "--porcelain", "--untracked-files=no").stdout.splitlines()
    if dirty:
        files = ", ".join(line[3:] for line in dirty[:8]) + (" …" if len(dirty) > 8 else "")
        out.append(
            f"Uncommitted changes in your checkout ({files}). Commit or stash them first, "
            "so the merge can't mix with your own work."
        )
    return out


def merge(pr_url: str) -> str:
    """Merge the job branch into its base in Don's own checkout. Refuses unless the base is
    checked out and the working tree is clean, so Don's own work is never touched."""
    repo, branch, base = parse_local_url(pr_url)
    if problems := blockers(pr_url):
        raise BooksError(" ".join(problems))
    out = _git(repo, "merge", "--no-ff", "--no-edit", "-m", f"Merge {branch} (Borgata job)", branch)
    if out.returncode != 0:
        _git(repo, "merge", "--abort")
        raise BooksError(f"merge failed (conflicts?): {out.stdout[-300:]}{out.stderr[-300:]}")
    return _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
