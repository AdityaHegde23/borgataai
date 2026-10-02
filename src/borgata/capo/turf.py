"""Turf: one git worktree per job, under `turf_root`, on the job's own branch (§8.3).

Fresh base (D-026): when the racket repo has an `origin` remote, the base branch is fetched
before a turf is created and new job branches start from `origin/<base>`; diffs and vetting
compare against that ref. Before a PR the branch is rebased onto a freshly fetched
`origin/<base>` if it fell behind. Fetch failures are logged, never fatal. Repos without a
remote behave as before.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import structlog

from borgata import tickets
from borgata.models import Job, Racket

log = structlog.get_logger(__name__)

FETCH_TIMEOUT_S = 60
REBASE_TIMEOUT_S = 300
# Borgata's own git work on a Capo's turf never runs repo hooks or fsmonitor.
_HARDENING = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


class TurfError(Exception):
    pass


@dataclass(frozen=True)
class Turf:
    path: Path
    branch: str
    base: str  # the base branch name: what the PR targets
    base_ref: str = ""  # what diffs and vetting compare against; empty = `base`

    @property
    def diff_base(self) -> str:
        return self.base_ref or self.base


@dataclass(frozen=True)
class Rebase:
    ok: bool
    conflicts: list[str] = field(default_factory=list)
    output: str = ""


def base_branch(racket: Racket) -> str:
    base = str(racket.settings.get("git", {}).get("base_branch", "main"))
    if not base or base.startswith("-"):
        raise TurfError(f"invalid base branch {base!r}")
    return base


def work_branch(racket: Racket) -> str:
    """Where task work goes by default (D-042): `git.work_branch`, else the base branch."""
    work = str(racket.settings.get("git", {}).get("work_branch") or "") or base_branch(racket)
    if work.startswith("-"):
        raise TurfError(f"invalid work branch {work!r}")
    return work


def target_branch(racket: Racket, job: Job) -> str:
    """The branch this job starts from and merges into: its own, else the work branch."""
    target = job.target_branch or work_branch(racket)
    if target.startswith("-"):
        raise TurfError(f"invalid target branch {target!r}")
    return target


def branch_for(racket: Racket, job: Job) -> str:
    """`<prefix><job-id>`, or `<prefix><ticket-slug>-<job-id>` for a job with a ticket."""
    prefix = str(racket.settings.get("git", {}).get("branch_prefix", "agent/"))
    slug = tickets.slug(job.ticket) if job.ticket else ""
    return f"{prefix}{slug}-{job.id}" if slug else f"{prefix}{job.id}"


def ensure_outside_repos(turf_root: Path) -> None:
    """Refuse a turf root inside any git repo: Claude Code would load a parent CLAUDE.md."""
    probe = turf_root
    while not probe.exists():
        probe = probe.parent
    out = _git(probe, "rev-parse", "--show-toplevel", check=False)
    if out.returncode == 0:
        raise TurfError(f"turf_root {turf_root} is inside the git repo {out.stdout.strip()}")


def has_origin(repo: Path) -> bool:
    return _git(repo, "remote", "get-url", "origin", check=False).returncode == 0


def fetch_base(repo: Path, base: str) -> bool:
    """Update `origin/<base>` from the remote. Failures (offline, auth) are logged only."""
    try:
        out = _git(
            repo,
            "fetch",
            "--no-tags",
            "origin",
            f"+refs/heads/{base}:refs/remotes/origin/{base}",
            check=False,
            timeout=FETCH_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        log.warning("base_fetch_timeout", repo=str(repo), base=base)
        return False
    if out.returncode != 0:
        log.warning("base_fetch_failed", repo=str(repo), base=base, error=out.stderr[-300:])
        return False
    return True


def base_ref(racket: Racket, branch: str | None = None) -> str:
    """`origin/<branch>` when the repo has that remote-tracking ref, else the local branch.
    `branch` defaults to the base branch."""
    base = branch or base_branch(racket)
    repo = racket.racket_path
    if has_origin(repo) and _has_ref(repo, f"refs/remotes/origin/{base}"):
        return f"origin/{base}"
    return base


def for_job(racket: Racket, job: Job, path: Path) -> Turf:
    """The Turf record for a job's existing worktree."""
    target = target_branch(racket, job)
    return Turf(path, branch_for(racket, job), target, base_ref(racket, target))


def create(racket: Racket, job: Job, turf_root: Path) -> Turf:
    """Create (or reuse, for a retry) the job's worktree. Never touches the racket's checkout."""
    ensure_outside_repos(turf_root)
    path = turf_root / racket.id / job.id
    branch = branch_for(racket, job)
    base = target_branch(racket, job)
    repo = racket.racket_path
    if has_origin(repo):
        fetch_base(repo, base)
    ensure_branch(racket, base)
    if (path / ".git").exists():
        return Turf(path, branch, base, base_ref(racket, base))
    path.parent.mkdir(parents=True, exist_ok=True)
    if _has_ref(repo, f"refs/heads/{branch}"):
        _git(repo, "worktree", "add", str(path), branch)
    else:
        start = base_ref(racket, base)  # origin/<base> when there is one: work starts fresh
        ref = f"refs/remotes/{start}" if start != base else f"refs/heads/{base}"
        if not _has_ref(repo, ref):
            raise TurfError(f"base branch {base!r} not found in {repo}")
        _git(repo, "worktree", "add", "--no-track", "-b", branch, str(path), start)
    return Turf(path, branch, base, base_ref(racket, base))


def ensure_branch(racket: Racket, branch: str) -> None:
    """A work branch that doesn't exist yet is created from the base branch (D-042). Only a
    new ref is written; Don's checkout and existing branches are untouched."""
    repo = racket.racket_path
    if _has_ref(repo, f"refs/heads/{branch}") or _has_ref(repo, f"refs/remotes/origin/{branch}"):
        return
    project = base_branch(racket)
    if branch == project:
        return  # the create() check reports a missing base branch
    _git(repo, "branch", "--no-track", branch, base_ref(racket, project))
    log.info("work_branch_created", repo=str(repo), branch=branch, start=project)


def remove(racket: Racket, turf: Path) -> None:
    _git(racket.racket_path, "worktree", "remove", "--force", str(turf), check=False)


def diff_paths(turf: Turf) -> list[str]:
    out = _git(turf.path, "diff", "--name-only", f"{turf.diff_base}...HEAD", check=False)
    return [line for line in out.stdout.splitlines() if line]


def head_sha(turf: Turf) -> str:
    return _git(turf.path, "rev-parse", "HEAD").stdout.strip()


def commits_ahead(turf: Turf) -> int:
    out = _git(turf.path, "rev-list", "--count", f"{turf.diff_base}..HEAD", check=False)
    return int(out.stdout.strip() or 0) if out.returncode == 0 else 0


def behind(turf: Turf) -> bool:
    """True if `diff_base` has commits the job branch doesn't."""
    out = _git(turf.path, "merge-base", "--is-ancestor", turf.diff_base, "HEAD", check=False)
    return out.returncode == 1


def rebase(turf: Turf, identity_env: dict[str, str]) -> Rebase:
    """Rebase the job branch onto `diff_base`, committing as the racket's identity if set.

    On conflict the rebase is aborted and the turf left as it was; the conflicting files
    are returned so the Capo can be sent back with them.
    """
    env = {
        **_env(),
        **(identity_env or _fallback_committer(turf)),
        "GIT_EDITOR": "true",
        "GIT_SEQUENCE_EDITOR": "true",
    }
    try:
        out = _git(
            turf.path,
            *_HARDENING,
            "rebase",
            "--no-autostash",
            turf.diff_base,
            check=False,
            env=env,
            timeout=REBASE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        _git(turf.path, "rebase", "--abort", check=False)
        return Rebase(False, [], "the rebase timed out")
    if out.returncode == 0:
        return Rebase(True, [], out.stdout[-2000:])
    conflicts = _git(turf.path, "diff", "--name-only", "--diff-filter=U", check=False)
    files = [line for line in conflicts.stdout.splitlines() if line]
    _git(turf.path, "rebase", "--abort", check=False)
    return Rebase(False, files, (out.stdout + out.stderr)[-2000:])


def _fallback_committer(turf: Turf) -> dict[str, str]:
    """No racket identity: if git has no user configured either, commit the rebase as the
    branch's own author, so replaying commits can't fail on 'please tell me who you are'."""
    if _git(turf.path, "config", "user.email", check=False).returncode == 0:
        return {}
    out = _git(turf.path, "log", "-1", "--format=%an%n%ae", check=False)
    lines = out.stdout.splitlines()
    if out.returncode != 0 or len(lines) < 2:
        return {}
    return {"GIT_COMMITTER_NAME": lines[0], "GIT_COMMITTER_EMAIL": lines[1]}


def _has_ref(repo: Path, ref: str) -> bool:
    return _git(repo, "rev-parse", "--verify", "-q", ref, check=False).returncode == 0


def _env() -> dict[str, str]:
    # Inherit the user's environment (ssh agent, credential helpers) but never prompt.
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def _git(
    cwd: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
    timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    head: list[str] = []
    rest = list(args)
    while rest[:1] == ["-c"]:  # config switches go before -C's subcommand
        head += rest[:2]
        rest = rest[2:]
    out = subprocess.run(
        ["git", *head, "-C", str(cwd), *rest],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env or _env(),
        stdin=subprocess.DEVNULL,
    )
    if check and out.returncode != 0:
        raise TurfError(f"git {' '.join(rest)} failed: {out.stderr.strip()}")
    return out
