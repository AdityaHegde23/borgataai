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


@dataclass(frozen=True)
class Racket:
    id: str
    name: str
    trade: str
    front: str
    racket_path: Path
    context_path: str
    rules_path: str
    dossier_path: Path  # Borgata-side: <dossiers_root>/<id>/ (raw/ + wiki/)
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
    priority: int = 3
    critical: bool = False
    attempts: int = 0
