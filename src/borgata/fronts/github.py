"""The `github` front (GitHub).

Registered so manifests validate; PR support lands in Phase 3.
"""

from __future__ import annotations

from pathlib import Path

from borgata.plugins.protocols import PrState


class GitHubFront:
    name = "github"

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        raise NotImplementedError("GitHub front: open_pr arrives in Phase 3")

    def pr_state(self, pr_url: str) -> PrState:
        raise NotImplementedError("GitHub front: pr_state arrives in Phase 3")
