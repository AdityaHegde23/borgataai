"""The `local` front: for rackets with no remote (side projects, plain folders).

A "PR" is the job branch itself, reviewed and merged by Don in the Books (diff, Merge, Send
back). URLs look like `local://<repo>?base=<branch>#<job branch>`. Agents never merge: this
front only reports whether Don has merged the branch into its base.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from borgata.local_urls import local_url, parse_local_url
from borgata.plugins.protocols import PrState

__all__ = ["LocalFront", "local_url", "parse_local_url"]


class LocalFront:
    name = "local"

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        # The turf shares the racket repo's refs, so the branch is already there to review.
        root = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        main_repo = Path(root).parent if root else repo
        return local_url(main_repo, branch, base)

    def pr_state(self, pr_url: str) -> PrState:
        repo, branch, base = parse_local_url(pr_url)
        if _git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}") is None:
            return PrState("rejected", "the job branch was deleted")
        merged = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", branch, base],
            capture_output=True,
            timeout=30,
        )
        return PrState("merged") if merged.returncode == 0 else PrState("open")


def _git(repo: Path, *args: str) -> str | None:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30
    )
    return out.stdout.strip() if out.returncode == 0 else None
