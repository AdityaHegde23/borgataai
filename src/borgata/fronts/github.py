"""The `github` front: push the job branch and open/read PRs with the `gh` CLI.

The token is `GH_TOKEN` from Keychain (`borgata` / `github_token`) if set, else gh's own
login. Agents never merge: this front has no merge method.
"""

from __future__ import annotations

import json
from pathlib import Path

from borgata.fronts._proc import FrontError, env, push_branch, run
from borgata.plugins.protocols import PrState


class GitHubFront:
    name = "github"

    def _env(self) -> dict[str, str]:
        return env("GH_TOKEN", "github_token")

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        e = self._env()
        push_branch(repo, branch, base, e)
        url = run(
            [
                "gh",
                "pr",
                "create",
                "--head",
                branch,
                "--base",
                base,
                "--title",
                title,
                "--body",
                body,
            ],
            repo,
            e,
        )
        if not url.startswith("http"):
            raise FrontError(f"gh pr create returned no URL: {url[:200]}")
        return url.splitlines()[-1]

    def pr_state(self, pr_url: str) -> PrState:
        raw = run(
            ["gh", "pr", "view", pr_url, "--json", "state,reviews,comments"],
            Path.home(),
            self._env(),
            timeout=60,
        )
        data = json.loads(raw)
        state = str(data.get("state", "")).upper()
        feedback = (
            "\n".join(
                str(item.get("body", "")).strip()
                for item in [*data.get("reviews", []), *data.get("comments", [])]
                if str(item.get("body", "")).strip()
            )[-4000:]
            or None
        )
        if state == "MERGED":
            return PrState("merged", feedback)
        if state == "CLOSED":
            return PrState("rejected", feedback)
        return PrState("open", feedback)
