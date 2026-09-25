"""The `generic` trade: no stack knowledge. Vetting is whatever the manifest lists (§11)."""

from __future__ import annotations

from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import VettingStepSpec


class GenericTrade:
    name = "generic"

    def vetting(self, racket: Racket) -> list[VettingStepSpec]:
        return []  # family-wide steps and manifest `vetting:` are added by the vetting runner

    def old_job_sources(self, racket: Racket) -> list[str]:
        return []

    def crew_floor(self, job: Job, diff_paths: list[str]) -> CrewName | None:
        return None

    def sitdown_triggers(self, job: Job, diff_paths: list[str]) -> list[str]:
        return []

    def contract_hints(self) -> str:
        return ""
