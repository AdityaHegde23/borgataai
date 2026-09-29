"""Import tasks from a racket's front as jobs (D-029): e.g. GitHub issues labelled
`borgata`. Deterministic, no LLM. Fronts are reached through the registry only; a front
without `list_tasks` simply has nothing to import. Each task is imported once per racket.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import structlog

from borgata.db import family, jobs, ledger, whispers
from borgata.db.tx import transaction
from borgata.models import Racket
from borgata.plugins.registry import Registry

log = structlog.get_logger(__name__)
BODY_CAP = 3000


def label_for(racket: Racket) -> str | None:
    cfg: Any = racket.settings.get("import_issues")
    return str(cfg.get("label") or "borgata") if isinstance(cfg, dict) else None


def import_tasks(
    conn: sqlite3.Connection, racket: Racket, registry: Registry, label: str, *, actor: str
) -> list[str]:
    """Create a job for each open task with `label` not imported before. Returns job ids."""
    front = registry.get("fronts", racket.front)
    list_tasks = getattr(front, "list_tasks", None)
    if list_tasks is None:
        return []
    tasks = list_tasks(racket.racket_path, label)  # network: outside any transaction
    key = f"imported_tasks:{racket.id}"
    created: list[str] = []
    with transaction(conn):
        seen = set(family.get_json(conn, key) or [])
        for task in tasks:
            if task.ticket in seen or jobs.with_ticket(conn, racket.id, task.ticket):
                seen.add(task.ticket)
                continue
            body = (task.body or "").strip()[:BODY_CAP]
            description = f"{body}\n\n{task.url}".strip() if task.url else body
            job = jobs.create(
                conn,
                racket.id,
                task.title[:200],
                description=description,
                source="don",
                ticket=task.ticket,
            )
            ledger.write(
                conn,
                actor,
                "task_imported",
                racket_id=racket.id,
                job_id=job.id,
                detail={"ticket": task.ticket, "label": label},
            )
            whispers.add(conn, "job_added", racket_id=racket.id, job_id=job.id)
            seen.add(task.ticket)
            created.append(job.id)
        family.put_json(conn, key, sorted(seen))
    return created
