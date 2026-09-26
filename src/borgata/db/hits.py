"""Repository for the `hits` table (Capo hits now; Consigliere and Underboss ticks later)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from borgata.clock import now_iso
from borgata.models import CrewName, HitStatus

Role = Literal["consigliere", "capo", "underboss"]


@dataclass(frozen=True)
class Hit:
    id: str
    racket_id: str | None
    job_id: str | None
    role: Role
    crew: CrewName | None
    model: str
    status: HitStatus
    session_id: str | None
    turf_path: str | None
    pid: int | None
    started_at: str | None
    ended_at: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    exit_reason: str | None
    result: dict[str, Any] | None
    log_path: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Hit:
        return cls(
            id=row["id"],
            racket_id=row["racket_id"],
            job_id=row["job_id"],
            role=row["role"],
            crew=row["crew"],
            model=row["model"],
            status=row["status"],
            session_id=row["session_id"],
            turf_path=row["turf_path"],
            pid=row["pid"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            cost_usd=row["cost_usd"],
            exit_reason=row["exit_reason"],
            result=json.loads(row["result"]) if row["result"] else None,
            log_path=row["log_path"],
        )


def new_id() -> str:
    return "h-" + uuid.uuid4().hex[:10]


def create(
    conn: sqlite3.Connection,
    *,
    role: Role,
    model: str,
    racket_id: str | None,
    job_id: str | None,
    crew: CrewName | None,
) -> str:
    hit_id = new_id()
    conn.execute(
        "INSERT INTO hits (id, racket_id, job_id, role, crew, model, status) "
        "VALUES (?, ?, ?, ?, ?, ?, 'queued')",
        (hit_id, racket_id, job_id, role, crew, model),
    )
    return hit_id


def claim_start(conn: sqlite3.Connection, hit_id: str) -> bool:
    """Atomically move a queued hit to running. False if another engine got there first."""
    cur = conn.execute(
        "UPDATE hits SET status = 'running', started_at = ?, heartbeat_at = ? "
        "WHERE id = ? AND status = 'queued'",
        (now_iso(), now_iso(), hit_id),
    )
    return cur.rowcount == 1


def set_running(
    conn: sqlite3.Connection, hit_id: str, *, pid: int, turf_path: Path, log_path: Path
) -> None:
    now = now_iso()
    conn.execute(
        "UPDATE hits SET status = 'running', pid = ?, turf_path = ?, log_path = ?, "
        "started_at = COALESCE(started_at, ?), heartbeat_at = ? WHERE id = ?",
        (pid, str(turf_path), str(log_path), now, now, hit_id),
    )


def set_crew(conn: sqlite3.Connection, hit_id: str, crew: CrewName, model: str) -> bool:
    """Re-route a hit that hasn't started yet (upgrade/downgrade by the engine)."""
    cur = conn.execute(
        "UPDATE hits SET crew = ?, model = ? WHERE id = ? AND status = 'queued'",
        (crew, model, hit_id),
    )
    return cur.rowcount == 1


def with_status(conn: sqlite3.Connection, *statuses: HitStatus) -> list[Hit]:
    marks = ", ".join("?" for _ in statuses)
    rows = conn.execute(
        f"SELECT * FROM hits WHERE status IN ({marks}) ORDER BY rowid", statuses
    ).fetchall()
    return [Hit.from_row(r) for r in rows]


def finish(
    conn: sqlite3.Connection,
    hit_id: str,
    *,
    status: HitStatus,
    exit_reason: str,
    session_id: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cost_usd: float | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        UPDATE hits SET status = ?, exit_reason = ?, session_id = ?, input_tokens = ?,
          output_tokens = ?, cost_usd = ?, result = ?, ended_at = ?
        WHERE id = ?
        """,
        (
            status,
            exit_reason,
            session_id,
            input_tokens,
            output_tokens,
            cost_usd,
            json.dumps(result, sort_keys=True) if result is not None else None,
            now_iso(),
            hit_id,
        ),
    )


def get(conn: sqlite3.Connection, hit_id: str) -> Hit | None:
    row = conn.execute("SELECT * FROM hits WHERE id = ?", (hit_id,)).fetchone()
    return Hit.from_row(row) if row else None
