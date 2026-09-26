"""The `azure_devops` front: push the job branch and open/read PRs with `az repos`.

Requires the Azure CLI with the devops extension, logged in (or `AZURE_DEVOPS_EXT_PAT`
from Keychain `borgata` / `azure_devops_pat`). Organisation and project come from the
repo's origin remote via `--detect`. Agents never merge.
"""

from __future__ import annotations

import json
from pathlib import Path

from borgata.fronts._proc import FrontError, env, push_branch, run
from borgata.plugins.protocols import PrState


class AzureDevOpsFront:
    name = "azure_devops"

    def _env(self) -> dict[str, str]:
        return env("AZURE_DEVOPS_EXT_PAT", "azure_devops_pat")

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        e = self._env()
        push_branch(repo, branch, base, e)
        raw = run(
            [
                "az",
                "repos",
                "pr",
                "create",
                "--detect",
                "true",
                "--source-branch",
                branch,
                "--target-branch",
                base,
                "--title",
                title,
                "--description",
                body,
                "--output",
                "json",
            ],
            repo,
            e,
        )
        data = json.loads(raw)
        url = data.get("url") or ""
        pr_id = data.get("pullRequestId")
        if not pr_id:
            raise FrontError("az repos pr create returned no id")
        return f"{url}#pr={pr_id}" if url else f"azure-devops-pr:{pr_id}"

    def pr_state(self, pr_url: str) -> PrState:
        pr_id = pr_url.rsplit("=", 1)[-1].rsplit(":", 1)[-1]
        raw = run(
            ["az", "repos", "pr", "show", "--id", pr_id, "--output", "json"],
            Path.home(),
            self._env(),
            timeout=60,
        )
        status = str(json.loads(raw).get("status", "")).lower()
        if status == "completed":
            return PrState("merged")
        if status == "abandoned":
            return PrState("rejected")
        return PrState("open")
