"""Contracts: the brief handed to a Capo (§8.2.3). Rendered from config/capo/contract.md.

In Phase 1 Don sends Capos by hand, so the contract is filled mechanically from the job;
from Phase 3 the Consigliere writes it (and the deterministic fallback uses this renderer).
"""

from __future__ import annotations

from pathlib import Path
from string import Template

from borgata.models import Job, Racket

# Structured result every Capo returns (passed as --json-schema).
RESULT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done", "partial", "blocked"]},
        "summary": {"type": "string"},
        "learnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "summary", "learnings"],
}


def render(
    template: Path,
    racket: Racket,
    job: Job,
    *,
    branch: str,
    base: str,
    dossier: Path,
    description: str | None = None,
    extra: str = "",
) -> str:
    """`description` is the Consigliere's contract body; by default the job's own text."""
    return Template(template.read_text()).substitute(
        title=job.title,
        description=description if description is not None else (job.description or ""),
        racket_name=racket.name,
        racket_id=racket.id,
        job_id=job.id,
        branch=branch,
        base=base,
        dossier=str(dossier),
        extra=f"\n{extra}\n" if extra else "",
    )
