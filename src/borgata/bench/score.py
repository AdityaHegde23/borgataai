"""Scoring a replayed case (§18 step 4). Pure functions plus git reads."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RunScore:
    case: str
    config: str
    outcome: str = "not run"  # pr | vetted | failed | blocked | error
    vetting_passed: bool = False
    files_touched: list[str] = field(default_factory=list)
    reference_files: list[str] = field(default_factory=list)
    convention_match: float | None = None  # Jaccard of files touched vs the real change
    interventions: int = 0  # sit-downs raised for Don
    wall_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    claude_usd: float = 0.0
    escalations: int = 0
    hits: int = 0
    note: str = ""


def jaccard(a: list[str], b: list[str]) -> float | None:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return None
    return len(sa & sb) / len(sa | sb)


def changed_files(repo: Path, rev_range: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", rev_range],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return sorted(line for line in out.stdout.splitlines() if line) if out.returncode == 0 else []


def reference_files(repo: Path, before: str, change: str | None) -> list[str]:
    return changed_files(repo, f"{before}..{change}") if change else []
