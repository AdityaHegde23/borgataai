"""Repository for `sitdowns` (HITL requests, §8.4). Details stay on the racket page."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Literal

from borgata.clock import now_iso

Urgency = Literal["low", "normal", "high"]


@dataclass(frozen=True)
class Sitdown:
    id: str
    racket_id: str
    job_id: str | None
    question: str
    options: list[str]
    context: str | None
    urgency: Urgency
    status: str
    answer: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Sitdown:
        return cls(
            id=row["id"],
            racket_id=row["racket_id"],
            job_id=row["job_id"],
            question=row["question"],
            options=json.loads(row["options"] or "[]"),
            context=row["context"],
            urgency=row["urgency"],
            status=row["status"],
            answer=row["answer"],
        )


# thread_id for a question asked without pausing the tick (D-038): no graph waits on it.
NO_WAIT_THREAD = "-"


def create(
    conn: sqlite3.Connection,
    *,
    racket_id: str,
    job_id: str | None,
    thread_id: str,
    question: str,
    options: list[str],
    context: str | None,
    urgency: Urgency,
) -> str:
    sitdown_id = "s-" + uuid.uuid4().hex[:10]
    conn.execute(
        "INSERT INTO sitdowns (id, racket_id, job_id, thread_id, question, options, context, "
        "urgency, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            sitdown_id,
            racket_id,
            job_id,
            thread_id,
            question,
            json.dumps(options),
            context,
            urgency,
            now_iso(),
        ),
    )
    return sitdown_id


def get(conn: sqlite3.Connection, sitdown_id: str) -> Sitdown | None:
    row = conn.execute("SELECT * FROM sitdowns WHERE id = ?", (sitdown_id,)).fetchone()
    return Sitdown.from_row(row) if row else None


def answered_for_job(conn: sqlite3.Connection, job_id: str) -> list[Sitdown]:
    rows = conn.execute(
        "SELECT * FROM sitdowns WHERE job_id = ? AND status = 'answered' ORDER BY created_at",
        (job_id,),
    ).fetchall()
    return [Sitdown.from_row(r) for r in rows]


def open_for_racket(conn: sqlite3.Connection, racket_id: str) -> list[Sitdown]:
    rows = conn.execute(
        "SELECT * FROM sitdowns WHERE racket_id = ? AND status = 'open' ORDER BY created_at",
        (racket_id,),
    ).fetchall()
    return [Sitdown.from_row(r) for r in rows]
