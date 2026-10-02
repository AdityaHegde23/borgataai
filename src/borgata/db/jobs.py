"""Repository for the `jobs` table. Callers own the transaction and the ledger row."""

from __future__ import annotations

import sqlite3
import uuid
from typing import Literal

from borgata import tickets
from borgata.clock import now_iso
from borgata.models import Job, JobStatus

JobSource = Literal["don", "consigliere"]


def new_id() -> str:
    return "j-" + uuid.uuid4().hex[:10]


def create(
    conn: sqlite3.Connection,
    racket_id: str,
    title: str,
    *,
    description: str | None = None,
    source: JobSource = "don",
    priority: int = 3,
    critical: bool = False,
    parent_id: str | None = None,
    ticket: str | None = None,
    target_branch: str | None = None,
) -> Job:
    """`ticket` is validated here (tickets.TicketError), whoever the caller is."""
    ticket = tickets.clean(ticket)
    now = now_iso()
    job_id = new_id()
    conn.execute(
        """
        INSERT INTO jobs (id, racket_id, parent_id, title, description, source, priority,
                          critical, ticket, target_branch, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            job_id,
            racket_id,
            parent_id,
            title,
            description,
            source,
            priority,
            int(critical),
            ticket,
            target_branch,
            now,
            now,
        ),
    )
    job = get(conn, job_id)
    assert job is not None
    return job


def get(conn: sqlite3.Connection, job_id: str) -> Job | None:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return Job.from_row(row) if row else None


def with_ticket(conn: sqlite3.Connection, racket_id: str, ticket: str) -> Job | None:
    row = conn.execute(
        "SELECT * FROM jobs WHERE racket_id = ? AND ticket = ? ORDER BY created_at LIMIT 1",
        (racket_id, ticket),
    ).fetchone()
    return Job.from_row(row) if row else None


def list_for_racket(
    conn: sqlite3.Connection, racket_id: str, status: JobStatus | None = None
) -> list[Job]:
    sql = "SELECT * FROM jobs WHERE racket_id = ?"
    params: list[object] = [racket_id]
    if status is not None:
        sql += " AND status = ?"
        params.append(status)
    rows = conn.execute(sql + " ORDER BY priority, created_at", params).fetchall()
    return [Job.from_row(r) for r in rows]


def checkout(conn: sqlite3.Connection, job_id: str, hit_id: str) -> bool:
    """Atomically claim a job for a hit (§7.2). False if someone else has it or it isn't open.

    Don's manual `send capo` may start a `backlog` job; the engine only takes `ready` ones.
    """
    now = now_iso()
    cur = conn.execute(
        """
        UPDATE jobs SET status = 'in_progress', claimed_by = ?, claimed_at = ?, updated_at = ?
        WHERE id = ? AND status IN ('backlog', 'ready')
        """,
        (hit_id, now, now, job_id),
    )
    return cur.rowcount == 1


def set_status(conn: sqlite3.Connection, job_id: str, status: JobStatus) -> None:
    now = now_iso()
    conn.execute(
        "UPDATE jobs SET status = ?, updated_at = ?, done_at = CASE WHEN ? = 'done' "
        "THEN ? ELSE done_at END WHERE id = ?",
        (status, now, status, now, job_id),
    )


def record_attempt(
    conn: sqlite3.Connection, job_id: str, crew: str, branch: str, *, counts: bool = True
) -> None:
    """Note which crew and branch worked the job; `counts=False` for hits lost to a reboot or
    a lay-low kill, which aren't the Capo's fault."""
    conn.execute(
        "UPDATE jobs SET attempts = attempts + ?, crew_used = ?, branch = ?, updated_at = ?, "
        "claimed_by = NULL WHERE id = ?",
        (1 if counts else 0, crew, branch, now_iso(), job_id),
    )
