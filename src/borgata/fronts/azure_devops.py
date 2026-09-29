"""The `azure_devops` front: push the job branch and open/read PRs with `az repos`.

Requires the Azure CLI with the devops extension, logged in (or `AZURE_DEVOPS_EXT_PAT`
from Keychain `borgata` / `azure_devops_pat`). Organisation and project come from the
repo's origin remote via `--detect`. Agents never merge.

A reviewer vote of -5 ("waiting for the author") reads as `changes_requested` (D-027).
`list_tasks` returns open work items tagged with the label, via `az boards query` (D-029).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from borgata.fronts._proc import FrontError, env, push_branch, run
from borgata.plugins.protocols import PrState, TaskRef

WAITING_FOR_AUTHOR = -5
_CLOSED_STATES = ("Closed", "Done", "Removed", "Resolved", "Completed")
_TAG = re.compile(r"<[^>]+>")
_SAFE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.:/-]{0,49}$")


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

    def update_pr(self, repo: Path, branch: str, base: str, pr_url: str) -> str:
        """The PR follows its source branch: pushing the branch updates it."""
        push_branch(repo, branch, base, self._env())
        return pr_url

    def pr_state(self, pr_url: str) -> PrState:
        pr_id = pr_url.rsplit("=", 1)[-1].rsplit(":", 1)[-1]
        raw = run(
            ["az", "repos", "pr", "show", "--id", pr_id, "--output", "json"],
            Path.home(),
            self._env(),
            timeout=60,
        )
        return parse_pr_state(json.loads(raw))

    def list_tasks(self, repo: Path, label: str) -> list[TaskRef]:
        if not _SAFE_LABEL.match(label):
            raise FrontError(f"label {label!r} can't be used in a work item query")
        closed = ", ".join(f"'{s}'" for s in _CLOSED_STATES)
        wiql = (
            "SELECT [System.Id], [System.Title], [System.Description] FROM workitems "
            f"WHERE [System.Tags] CONTAINS '{label}' AND [System.State] NOT IN ({closed}) "
            "ORDER BY [System.Id]"
        )
        raw = run(
            ["az", "boards", "query", "--detect", "true", "--wiql", wiql, "--output", "json"],
            repo,
            self._env(),
            timeout=60,
        )
        return parse_work_items(json.loads(raw or "[]"))


def parse_pr_state(data: dict[str, Any]) -> PrState:
    """`az repos pr show` -> PrState."""
    status = str(data.get("status", "")).lower()
    if status == "completed":
        return PrState("merged")
    if status == "abandoned":
        return PrState("rejected")
    waiting = sorted(
        str(r.get("uniqueName") or r.get("displayName") or r.get("id") or "?")
        for r in data.get("reviewers") or []
        if isinstance(r, dict) and r.get("vote") == WAITING_FOR_AUTHOR
    )
    if waiting:
        feedback = "Waiting for the author (vote -5) from: " + ", ".join(waiting)
        return PrState("changes_requested", feedback, "|".join(waiting))
    return PrState("open")


def parse_work_items(data: object) -> list[TaskRef]:
    if not isinstance(data, list):
        raise FrontError("az boards query returned no list")
    out: list[TaskRef] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        fields = item.get("fields") or {}
        item_id = item.get("id") or fields.get("System.Id")
        if not isinstance(item_id, int):
            continue
        body = _TAG.sub(" ", str(fields.get("System.Description") or ""))
        out.append(
            TaskRef(
                ticket=f"AB#{item_id}",
                title=str(fields.get("System.Title") or f"Work item {item_id}"),
                body=" ".join(body.split()),
                url=str(item.get("url") or ""),
            )
        )
    return out
