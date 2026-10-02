"""Branch names Don can choose for a racket's work, and when Borgata may merge (D-042).

Borgata merges by itself only into a work branch Don chose, with "Wait for me to merge"
off, and never into the racket's base branch, `main` or `master`. Everything else waits
for Don. This is code, not a prompt: agents can't change it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from borgata.models import Job, Racket

ALWAYS_PROTECTED = frozenset({"main", "master"})
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")


def valid(name: str) -> bool:
    """A conservative subset of `git check-ref-format --branch`."""
    return bool(
        _NAME.match(name)
        and ".." not in name
        and "//" not in name
        and not name.endswith(("/", ".", ".lock"))
        and "/." not in name
    )


def protected(racket: Racket) -> frozenset[str]:
    base = str(racket.settings.get("git", {}).get("base_branch") or "main")
    return ALWAYS_PROTECTED | {base}


def auto_merge_on(racket: Racket) -> bool:
    return bool(racket.settings.get("git", {}).get("auto_merge"))


def why_wait(racket: Racket, job: Job, target: str) -> str | None:
    """None if Borgata may merge this job's work into `target` itself; else why it waits."""
    if not auto_merge_on(racket):
        return "“Wait for me to merge” is on"
    if target in protected(racket):
        return f"{target!r} is protected: only Don merges into it"
    if racket.front != "local":
        return "this racket's work goes to a git host: merge the PR there"
    if job.critical:
        return "critical tasks always wait for Don"
    return None
