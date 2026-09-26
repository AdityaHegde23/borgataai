"""Helpers for the vetting and trade tests: throwaway turfs, fake plugins, a fake key."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from borgata.config import VettingSettings
from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import VettingResult, VettingStepSpec

GITLEAKS = shutil.which("gitleaks") or "/opt/homebrew/bin/gitleaks"
needs_gitleaks = pytest.mark.skipif(
    shutil.which(GITLEAKS) is None, reason="gitleaks is not installed"
)

# An AWS-style access key id that is not real, assembled so this file itself stays clean.
FAKE_KEY = "AKIA" + "Q4ZT7XN2LBW5RJ3M"

BRANCH = "agent/job-1"
_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")


def vetting_settings(**overrides: Any) -> VettingSettings:
    return VettingSettings(gitleaks_bin=GITLEAKS).model_copy(update=overrides)


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *_IDENTITY, *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def commit(repo: Path, message: str, files: dict[str, str] | None = None) -> str:
    for name, content in (files or {}).items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def new_turf(path: Path) -> Path:
    """A repo with one commit on `main`, checked out on the job branch `agent/job-1`."""
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    commit(path, "chore: init", {"README.md": "demo\n"})
    git(path, "checkout", "-q", "-b", BRANCH)
    return path


def racket(path: Path, *, trade: str = "generic", **settings: object) -> Racket:
    return Racket(
        id="demo",
        name="Demo",
        trade=trade,
        front="github",
        racket_path=path,
        context_path=".borgata/context.md",
        rules_path=".borgata/rules.md",
        dossier_path=path.parent / "dossier",
        settings={"git": {"base_branch": "main", "branch_prefix": "agent/"}, **settings},
    )


def job() -> Job:
    return Job(id="job-1", racket_id="demo", title="Do the thing")


def context(turf: Path, name: str, **fields: Any) -> VettingStepSpec:
    """A spec for step `name` with the context the runner would fill in for `turf`."""
    base = git(turf, "rev-parse", "main")
    head = git(turf, "rev-parse", "HEAD")
    defaults: dict[str, Any] = {"base": base, "head": head, "branch": BRANCH}
    return replace(VettingStepSpec(name, name, branch_prefix="agent/"), **{**defaults, **fields})


class FakeTrade:
    """A trade whose vetting is a fixed list, set per test through the class attribute."""

    name = "fake"
    specs: list[VettingStepSpec] = []

    def vetting(self, racket: Racket) -> list[VettingStepSpec]:
        return list(self.specs)

    def old_job_sources(self, racket: Racket) -> list[str]:
        return []

    def crew_floor(self, job: Job, diff_paths: list[str]) -> CrewName | None:
        return None

    def sitdown_triggers(self, job: Job, diff_paths: list[str]) -> list[str]:
        return []

    def contract_hints(self) -> str:
        return ""


class BoomStep:
    name = "boom"

    def __init__(self, settings: VettingSettings | None = None) -> None:
        pass

    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult:
        raise RuntimeError("kaboom")
