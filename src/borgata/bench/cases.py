"""Benchmark cases: past jobs from a racket's history, and the configurations to compare.

A cases file (YAML):

    repo: /path/to/a/racket/repo       # any git repo with history
    trade: python                      # trade plugin for vetting (default generic)
    vetting:                           # extra vetting commands, as in a manifest
      - {name: tests, cmd: "uv run pytest -q"}
    configurations: [plain_local, plain_claude, borgata_local]   # default: all
    cases:
      - id: add-export
        kind: feature
        before: 1a2b3c4                # the commit before the real change
        change: 5d6e7f8                # the real change (for convention match)
        title: Add a CSV export
        description: |
          Users need to export orders as CSV from the admin page.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

ConfigName = Literal[
    "plain_local",  # Claude Code headless on the local crew, job text as the contract
    "plain_claude",  # Claude Code headless on Claude (Opus)
    "borgata_local",  # Consigliere (agent, local model) + vetting + old jobs + escalation
    "borgata_claude",  # the same with the Claude crew as the Capo floor
    "borgata_fallback",  # Borgata with the deterministic Consigliere policy (no model)
]
ALL_CONFIGS: tuple[ConfigName, ...] = (
    "plain_local",
    "plain_claude",
    "borgata_local",
    "borgata_claude",
    "borgata_fallback",
)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$")
    kind: str = "change"
    before: str
    change: str | None = None
    title: str
    description: str = ""


class VettingCmd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    cmd: str


class CasesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo: Path
    trade: str = "generic"
    base_branch: str = "main"
    vetting: list[VettingCmd] = []
    configurations: list[ConfigName] = list(ALL_CONFIGS)
    max_ticks: int = Field(12, ge=1, le=60)
    cases: list[Case] = Field(min_length=1)


def load(path: Path) -> CasesFile:
    data = yaml.safe_load(path.read_text())
    spec = CasesFile.model_validate(data)
    if not spec.repo.is_absolute():
        spec.repo = (path.parent / spec.repo).resolve()
    return spec
