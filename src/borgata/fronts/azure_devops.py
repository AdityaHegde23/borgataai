"""The `azure_devops` front (Azure DevOps).

Registered so manifests validate; PR support lands in Phase 3.
"""

from __future__ import annotations

from pathlib import Path

from borgata.plugins.protocols import PrState


class AzureDevOpsFront:
    name = "azure_devops"

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        raise NotImplementedError("Azure DevOps front: open_pr arrives in Phase 3")

    def pr_state(self, pr_url: str) -> PrState:
        raise NotImplementedError("Azure DevOps front: pr_state arrives in Phase 3")
