"""The `github` front: push the job branch and open/read PRs with the `gh` CLI.

The token is `GH_TOKEN` from Keychain (`borgata` / `github_token`) if set, else gh's own
login. Agents never merge: this front has no merge method.

Also: `update_pr` pushes to a PR whose review asked for changes (D-027), and `list_tasks`
lists open issues with a label, to import as jobs (D-029).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from borgata.fronts._proc import FrontError, env, push_branch, run
from borgata.plugins.protocols import PrState, TaskRef

FEEDBACK_CAP = 4000
TASKS_LIMIT = 100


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

    def update_pr(self, repo: Path, branch: str, base: str, pr_url: str) -> str:
        """The PR follows its head branch: pushing the branch updates it."""
        push_branch(repo, branch, base, self._env())
        return pr_url

    def pr_state(self, pr_url: str) -> PrState:
        raw = run(
            ["gh", "pr", "view", pr_url, "--json", "state,reviewDecision,reviews,comments"],
            Path.home(),
            self._env(),
            timeout=60,
        )
        return parse_pr_state(json.loads(raw))

    def list_tasks(self, repo: Path, label: str) -> list[TaskRef]:
        raw = run(
            [
                "gh",
                "issue",
                "list",
                "--state",
                "open",
                "--label",
                label,
                "--limit",
                str(TASKS_LIMIT),
                "--json",
                "number,title,body,labels,url",
            ],
            repo,
            self._env(),
            timeout=60,
        )
        return parse_issues(json.loads(raw or "[]"))


def parse_pr_state(data: dict[str, Any]) -> PrState:
    """`gh pr view --json state,reviewDecision,reviews,comments` -> PrState."""
    state = str(data.get("state", "")).upper()
    reviews: list[dict[str, Any]] = [r for r in data.get("reviews") or [] if isinstance(r, dict)]
    comments: list[dict[str, Any]] = [c for c in data.get("comments") or [] if isinstance(c, dict)]
    requested = [r for r in reviews if str(r.get("state", "")).upper() == "CHANGES_REQUESTED"]
    lead = [str(requested[-1].get("body", "")).strip()] if requested else []
    rest = [str(item.get("body", "")).strip() for item in [*reviews, *comments]]
    lines = list(dict.fromkeys(line for line in [*lead, *rest] if line))
    feedback = "\n".join(lines)[-FEEDBACK_CAP:] or None
    if state == "MERGED":
        return PrState("merged", feedback)
    if state == "CLOSED":
        return PrState("rejected", feedback)
    if str(data.get("reviewDecision") or "").upper() == "CHANGES_REQUESTED" and requested:
        latest = requested[-1]
        review = str(latest.get("id") or latest.get("submittedAt") or len(requested))
        return PrState("changes_requested", feedback, review)
    return PrState("open", feedback)


def parse_issues(data: object) -> list[TaskRef]:
    if not isinstance(data, list):
        raise FrontError("gh issue list returned no list")
    out: list[TaskRef] = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("number"), int):
            continue
        labels = tuple(
            str(lbl.get("name", "")) for lbl in item.get("labels") or [] if isinstance(lbl, dict)
        )
        out.append(
            TaskRef(
                ticket=f"#{item['number']}",
                title=str(item.get("title") or f"Issue #{item['number']}"),
                body=str(item.get("body") or ""),
                url=str(item.get("url") or ""),
                labels=labels,
            )
        )
    return out
