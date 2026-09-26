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
    """One vetting step to run: `step` names a VettingStep plugin; `cmd` is for the `cmd` step."""

    name: str
    step: str = "cmd"
    cmd: str | None = None


@dataclass(frozen=True)
class VettingResult:
    passed: bool
    output: str  # trimmed


@dataclass(frozen=True)
class PrState:
    state: Literal["open", "merged", "rejected"]
    feedback: str | None = None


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
    """A git host: opens PRs and reports their state."""

    name: str

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str: ...
    def pr_state(self, pr_url: str) -> PrState: ...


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
