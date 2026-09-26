"""Turf: one git worktree per job, under `turf_root`, on the job's own branch (§8.3)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from borgata.models import Job, Racket


class TurfError(Exception):
    pass


@dataclass(frozen=True)
class Turf:
    path: Path
    branch: str
    base: str


def branch_for(racket: Racket, job: Job) -> str:
    prefix = str(racket.settings.get("git", {}).get("branch_prefix", "agent/"))
    return f"{prefix}{job.id}"


def ensure_outside_repos(turf_root: Path) -> None:
    """Refuse a turf root inside any git repo: Claude Code would load a parent CLAUDE.md."""
    probe = turf_root
    while not probe.exists():
        probe = probe.parent
    out = _git(probe, "rev-parse", "--show-toplevel", check=False)
    if out.returncode == 0:
        raise TurfError(f"turf_root {turf_root} is inside the git repo {out.stdout.strip()}")


def create(racket: Racket, job: Job, turf_root: Path) -> Turf:
    """Create (or reuse, for a retry) the job's worktree. Never touches the racket's checkout."""
    ensure_outside_repos(turf_root)
    path = turf_root / racket.id / job.id
    branch = branch_for(racket, job)
    base = str(racket.settings.get("git", {}).get("base_branch", "main"))
    if (path / ".git").exists():
        return Turf(path, branch, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    repo = racket.racket_path
    if (
        _git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode
        == 0
    ):
        _git(repo, "worktree", "add", str(path), branch)
    else:
        start = base if _has_ref(repo, f"refs/heads/{base}") else f"origin/{base}"
        if not _has_ref(repo, f"refs/heads/{base}") and not _has_ref(
            repo, f"refs/remotes/origin/{base}"
        ):
            raise TurfError(f"base branch {base!r} not found in {repo}")
        _git(repo, "worktree", "add", "-b", branch, str(path), start)
    return Turf(path, branch, base)


def remove(racket: Racket, turf: Path) -> None:
    _git(racket.racket_path, "worktree", "remove", "--force", str(turf), check=False)


def diff_paths(turf: Turf) -> list[str]:
    out = _git(turf.path, "diff", "--name-only", f"{turf.base}...HEAD", check=False)
    return [line for line in out.stdout.splitlines() if line]


def head_sha(turf: Turf) -> str:
    return _git(turf.path, "rev-parse", "HEAD").stdout.strip()


def commits_ahead(turf: Turf) -> int:
    out = _git(turf.path, "rev-list", "--count", f"{turf.base}..HEAD", check=False)
    return int(out.stdout.strip() or 0) if out.returncode == 0 else 0


def _has_ref(repo: Path, ref: str) -> bool:
    return _git(repo, "rev-parse", "--verify", "-q", ref, check=False).returncode == 0


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=60)
    if check and out.returncode != 0:
        raise TurfError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out
