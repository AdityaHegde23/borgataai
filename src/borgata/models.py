"""Domain records read from the Books (SQLite). Plain, immutable values."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

CrewName = Literal["local", "claude"]
Priority = Literal["P1", "P2", "P3", "P4"]
RacketStatus = Literal["active", "paused", "sitdown", "archived"]
JobStatus = Literal[
    "backlog",
    "ready",
    "in_progress",
    "vetting",
    "in_review",
    "done",
    "blocked",
    "sitdown",
    "failed",
    "cancelled",
]
HitStatus = Literal["queued", "running", "succeeded", "failed", "timeout", "killed"]


@dataclass(frozen=True)
class Racket:
    id: str
    name: str
    trade: str
    front: str
    racket_path: Path
    context_path: str
    rules_path: str
    dossier_path: Path  # <racket>/.borgata/dossier/: raw/ + wiki/ (D-037)
    blessed: bool = False
    status: RacketStatus = "active"
    priority: Priority = "P3"
    crew: CrewName = "local"
    consigliere_crew: CrewName = "local"
    allow_escalation: bool = True
    description: str | None = None
    deadline: str | None = None
    associates: tuple[str, ...] = ()
    settings: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Racket:
        return cls(
            id=row["id"],
            name=row["name"],
            trade=row["trade"],
            front=row["front"],
            racket_path=Path(row["racket_path"]),
            context_path=row["context_path"],
            rules_path=row["rules_path"],
            dossier_path=Path(row["dossier_path"]),
            blessed=bool(row["blessed"]),
            status=row["status"],
            priority=row["priority"],
            crew=row["crew"],
            consigliere_crew=row["consigliere_crew"],
            allow_escalation=bool(row["allow_escalation"]),
            description=row["description"],
            deadline=row["deadline"],
            associates=tuple(json.loads(row["associates"])),
            settings=json.loads(row["settings"]),
        )


@dataclass(frozen=True)
class Job:
    id: str
    racket_id: str
    title: str
    description: str | None = None
    source: str = "don"
    status: JobStatus = "backlog"
    priority: int = 3
    critical: bool = False
    attempts: int = 0
    crew_used: CrewName | None = None
    branch: str | None = None
    pr_url: str | None = None
    created_at: str = ""
    ticket: str | None = None  # an outside reference, e.g. PROJ-123 or #45 (D-028)
    target_branch: str | None = None  # where its work merges; None: the racket's work branch
    seq: int | None = None  # #1, #2, … within the racket (D-043)
    parent_id: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Job:
        return cls(
            id=row["id"],
            racket_id=row["racket_id"],
            title=row["title"],
            description=row["description"],
            source=row["source"],
            status=row["status"],
            priority=row["priority"],
            critical=bool(row["critical"]),
            attempts=row["attempts"],
            crew_used=row["crew_used"],
            branch=row["branch"],
            pr_url=row["pr_url"],
            created_at=row["created_at"],
            ticket=row["ticket"] if "ticket" in row.keys() else None,  # noqa: SIM118 (Row)
            target_branch=row["target_branch"] if "target_branch" in row.keys() else None,  # noqa: SIM118
            seq=row["seq"] if "seq" in row.keys() else None,  # noqa: SIM118
            parent_id=row["parent_id"] if "parent_id" in row.keys() else None,  # noqa: SIM118
        )
