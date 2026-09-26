"""Vetting report: what ran on which commit, and whether all of it passed (§11)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DEFAULT_OUTPUT_CHARS = 4000


def trim(text: str, limit: int = DEFAULT_OUTPUT_CHARS) -> str:
    """Keep the tail of `text` (errors and summaries come last), marking what was cut."""
    if len(text) <= limit:
        return text
    cut = len(text) - limit
    return f"[... {cut} chars trimmed ...]\n{text[-limit:]}"


@dataclass(frozen=True)
class StepReport:
    name: str
    step: str  # the VettingStep plugin that ran it
    passed: bool
    output: str  # trimmed
    duration_s: float


@dataclass(frozen=True)
class VettingReport:
    passed: bool
    head_sha: str  # the commit vetting ran on; open_pr checks the branch is still there
    base_sha: str
    branch: str
    steps: tuple[StepReport, ...]

    @property
    def failed(self) -> tuple[StepReport, ...]:
        return tuple(s for s in self.steps if not s.passed)

    def summary(self) -> str:
        """Plain text for the agent, and for the Capo on retry (`--resume` feedback)."""
        head = self.head_sha[:12] or "unknown HEAD"
        names = ", ".join(s.name for s in self.steps)
        if self.passed:
            return f"Vetting passed on {self.branch} @ {head}: {names}."
        lines = [
            f"Vetting failed on {self.branch} @ {head}: "
            f"{len(self.failed)} of {len(self.steps)} steps failed.",
            "Passed: " + (", ".join(s.name for s in self.steps if s.passed) or "none") + ".",
        ]
        for s in self.failed:
            lines += ["", f"## {s.name} failed ({s.duration_s:.1f}s)", s.output.rstrip()]
        return "\n".join(lines)

    def as_detail(self) -> dict[str, Any]:
        """Compact form for a ledger row or a hit record (no step output)."""
        return {
            "passed": self.passed,
            "head_sha": self.head_sha,
            "base_sha": self.base_sha,
            "branch": self.branch,
            "steps": [
                {"name": s.name, "passed": s.passed, "duration_s": round(s.duration_s, 2)}
                for s in self.steps
            ],
        }
