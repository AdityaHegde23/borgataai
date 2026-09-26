"""Commit hygiene: conventional subjects, no merge commits, the job branch name (§11).

Every commit in base..HEAD needs a subject `type(scope)?: subject` with a conventional type.
The turf must be on the expected job branch, and that branch must start with the racket's
`git.branch_prefix`. A branch with no commits fails: there is nothing to vet.
"""

from __future__ import annotations

import re
from pathlib import Path

from borgata.config import VettingSettings
from borgata.plugins.protocols import VettingResult, VettingStepSpec
from borgata.vetting import git

TYPES = (
    "feat",
    "fix",
    "docs",
    "refactor",
    "test",
    "chore",
    "perf",
    "build",
    "ci",
    "style",
    "revert",
)
SUBJECT = re.compile(rf"^(?:{'|'.join(TYPES)})(?:\([^()\s]+\))?: \S.*$")
DEFAULT_PREFIX = "agent/"


class CommitHygieneStep:
    """Vetting step `commit_hygiene`."""

    name = "commit_hygiene"

    def __init__(self, settings: VettingSettings | None = None) -> None:
        self.settings = settings or VettingSettings()

    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult:
        if not spec.base or not spec.head:
            return VettingResult(False, "Hygiene needs the base and HEAD commits; failing closed.")
        try:
            commits = _commits(turf, spec.base, spec.head)
            branch = git.current_branch(turf)
        except git.GitError as exc:
            return VettingResult(False, f"Hygiene could not read the branch: {exc}")
        problems = branch_problems(branch, spec.branch, spec.branch_prefix)
        if not commits:
            problems.append("no commits on the branch")
        problems += [p for c in commits if (p := commit_problem(*c))]
        if problems:
            return VettingResult(
                False,
                "Commit hygiene failed:\n"
                + "\n".join(f"- {p}" for p in problems)
                + "\nSubjects must look like `type(scope): subject` with type one of "
                + ", ".join(TYPES)
                + ". Rewrite the commits (no merges) rather than adding fix-ups.",
            )
        return VettingResult(True, f"{len(commits)} commit(s) on {branch} look clean.")


def branch_problems(current: str | None, expected: str | None, prefix: str | None) -> list[str]:
    prefix = DEFAULT_PREFIX if prefix is None else prefix
    if current is None:
        return ["HEAD is detached; the turf must be on the job branch"]
    problems: list[str] = []
    if expected is not None and current != expected:
        problems.append(f"on branch {current!r}, expected the job branch {expected!r}")
    if not current.startswith(prefix):
        problems.append(f"branch {current!r} does not start with {prefix!r}")
    return problems


def commit_problem(sha: str, parents: list[str], subject: str) -> str | None:
    if len(parents) > 1:
        return f"{sha[:12]} is a merge commit"
    if not SUBJECT.match(subject):
        return f"{sha[:12]} subject is not conventional: {subject[:100]!r}"
    return None


def _commits(turf: Path, base: str, head: str) -> list[tuple[str, list[str], str]]:
    out = git.run(turf, "log", "--format=%H%x1f%P%x1f%s%x1e", f"{base}..{head}")
    commits: list[tuple[str, list[str], str]] = []
    for record in out.stdout.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, subject = record.split("\x1f", 2)
        commits.append((sha, parents.split(), subject))
    return commits
