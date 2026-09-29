"""Plugin interfaces (docs/PROJECT.md §5). The core depends on these, never on implementations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from borgata.models import CrewName, Job, Racket

PluginKind = Literal["trades", "crews", "fronts", "wire_channels", "vetting_steps"]
PLUGIN_KINDS: tuple[PluginKind, ...] = (
    "trades",
    "crews",
    "fronts",
    "wire_channels",
    "vetting_steps",
)


@dataclass(frozen=True)
class VettingStepSpec:
    """One vetting step to run: `step` names a VettingStep plugin; `cmd` is for the `cmd` step.

    Trades and manifests set `name`, `step`, `cmd` and optionally `timeout_s`. The vetting
    runner fills in the rest (the turf's resolved base and HEAD commits, the job branch, the
    racket's branch prefix and the contract's allowed paths) before handing the spec to a step.
    """

    name: str
    step: str = "cmd"
    cmd: str | None = None
    timeout_s: float | None = None  # `cmd` only; None means the family default
    base: str | None = None  # resolved base commit (set by the runner)
    head: str | None = None  # resolved HEAD commit of the turf (set by the runner)
    branch: str | None = None  # expected job branch (set by the runner)
    branch_prefix: str | None = None  # the racket's git.branch_prefix (set by the runner)
    allowed_paths: tuple[str, ...] = ()  # the contract's path globs; empty = any (set by runner)
    # Explicit extra environment for commands: the racket's git identity (set by the runner).
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class VettingResult:
    passed: bool
    output: str  # trimmed by the runner; never contains a secret value


PrStateName = Literal["open", "merged", "rejected", "changes_requested"]


@dataclass(frozen=True)
class PrState:
    """What the front says about a PR. `changes_requested`: still open, but a reviewer asked
    for changes (D-027); `review` identifies that request, so the engine acts on it once."""

    state: PrStateName
    feedback: str | None = None
    review: str | None = None


@dataclass(frozen=True)
class TaskRef:
    """An open task on the front (e.g. a labelled GitHub issue) that can become a job (D-029).

    `ticket` is the job's ticket, e.g. `#45`."""

    ticket: str
    title: str
    body: str = ""
    url: str = ""
    labels: tuple[str, ...] = ()


@runtime_checkable
class Trade(Protocol):
    """What kind of racket this is. A trade may only add restrictions, never remove them."""

    name: str

    def vetting(self, racket: Racket) -> list[VettingStepSpec]: ...
    def old_job_sources(self, racket: Racket) -> list[str]: ...
    def crew_floor(self, job: Job, diff_paths: list[str]) -> CrewName | None: ...
    def sitdown_triggers(self, job: Job, diff_paths: list[str]) -> list[str]: ...
    def contract_hints(self) -> str: ...


@runtime_checkable
class Crew(Protocol):
    """A model backend for Capo hits. Builds its environment explicitly from an allowlist."""

    name: CrewName
    model: str

    def build_env(self, source: Mapping[str, str] | None = None) -> dict[str, str]:
        """The hit's whole environment, built from `source` (default os.environ) by allowlist."""
        ...

    def claude_args(self, budget_usd: float | None) -> list[str]: ...

    def cost_usd(self, result: Mapping[str, Any]) -> float:
        """What the hit really cost, from Claude Code's JSON result."""
        ...


@runtime_checkable
class Front(Protocol):
    """A git host: opens PRs and reports their state.

    Optional methods, called only if a front has them (`PrUpdater`, `TaskLister` below):
    - `update_pr(repo, branch, base, pr_url) -> str`: push the job branch to an open PR
      (after changes were requested) and return its URL; without it `open_pr` is used.
    - `list_tasks(repo, label) -> list[TaskRef]`: open tasks carrying `label` (D-029).
    """

    name: str

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str: ...
    def pr_state(self, pr_url: str) -> PrState: ...


@runtime_checkable
class PrUpdater(Protocol):
    """Optional front method: push the job branch to its already-open PR."""

    def update_pr(self, repo: Path, branch: str, base: str, pr_url: str) -> str: ...


@runtime_checkable
class TaskLister(Protocol):
    """Optional front method: open tasks with a label, to import as jobs (D-029)."""

    def list_tasks(self, repo: Path, label: str) -> list[TaskRef]: ...


@runtime_checkable
class WireChannel(Protocol):
    name: str

    def send(self, message: str, *, urgent: bool) -> bool: ...


@runtime_checkable
class VettingStep(Protocol):
    name: str

    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult: ...


PROTOCOLS: dict[PluginKind, type] = {
    "trades": Trade,
    "crews": Crew,
    "fronts": Front,
    "wire_channels": WireChannel,
    "vetting_steps": VettingStep,
}
