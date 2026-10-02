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
    page before he clicks, so Merge never just fails.

    Don's own uncommitted work only blocks a merge that would touch the same files (D-045):
    the merge result is computed first with `git merge-tree`, without touching his checkout.
    """
    repo, branch, base = parse_local_url(pr_url)
    out: list[str] = []
    current = _git(repo, "branch", "--show-current").stdout.strip()
    if current != base:
        out.append(
            f"Your checkout is on {current or 'no branch'!r}, not {base!r}. "
            f"Run: git -C '{repo}' checkout {base}"
        )
        return out
    tree = _git(repo, "merge-tree", "--write-tree", "--name-only", base, branch)
    lines = tree.stdout.splitlines()
    if tree.returncode == 1:
        files = [ln for ln in lines[1:] if ln and not ln.startswith(("Auto-merging", "CONFLICT"))]
        out.append(
            f"The task's changes conflict with {base!r} in: {_list(files)}. "
            "Send it back so the Capo rebases it."
        )
        return out
    if tree.returncode != 0 or not lines:
        out.append(f"git couldn't work out the merge: {tree.stderr.strip()[-200:]}")
        return out
    touched = set(_git(repo, "diff", "--name-only", base, lines[0]).stdout.splitlines())
    yours = {
        ln[3:].split(" -> ")[-1]
        for ln in _git(repo, "status", "--porcelain", "--untracked-files=all").stdout.splitlines()
        if len(ln) > 3
    }
    if overlap := sorted(touched & yours):
        out.append(
            f"You have uncommitted changes in files this merge would change: {_list(overlap)}. "
            "Commit or stash those first. (Your other uncommitted work doesn't matter.)"
        )
    return out


def _list(files: list[str]) -> str:
    return ", ".join(files[:8]) + (" …" if len(files) > 8 else "") if files else "(unknown)"


def merge(pr_url: str) -> str:
    """Merge the job branch into its base in Don's own checkout. Refuses unless the base is
    checked out, the merge is clean, and it changes none of the files Don has uncommitted
    work in, so his own work is never touched (D-045)."""
    repo, branch, base = parse_local_url(pr_url)
    if problems := blockers(pr_url):
        raise BooksError(" ".join(problems))
    out = _git(repo, "merge", "--no-ff", "--no-edit", "-m", f"Merge {branch} (Borgata job)", branch)
    if out.returncode != 0:
        _git(repo, "merge", "--abort")
        raise BooksError(f"merge failed (conflicts?): {out.stdout[-300:]}{out.stderr[-300:]}")
    return _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
