"""Job chains (D-043): dependencies and parent/child splits, all within one racket.

A job may start when every job it depends on is finished (done or cancelled) and it has no
open children (a split parent is an umbrella; its children do the work). Refusals are
plain strings so tools can hand them to the agent and the Books can show them to Don.
"""

from __future__ import annotations

import sqlite3

FINISHED = ("done", "cancelled")


class ChainError(ValueError):
    pass


def resolve(conn: sqlite3.Connection, racket_id: str, ref: str) -> str:
    """A job id or '#7' within this racket → the job id. Refuses other rackets' jobs."""
    ref = ref.strip()
    if ref.startswith("#") and ref[1:].isdigit():
        row = conn.execute(
            "SELECT id FROM jobs WHERE racket_id = ? AND seq = ?", (racket_id, int(ref[1:]))
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM jobs WHERE racket_id = ? AND id = ?", (racket_id, ref)
        ).fetchone()
    if row is None:
        raise ChainError(f"no task {ref!r} in this racket")
    return str(row[0])


def add_deps(conn: sqlite3.Connection, job_id: str, racket_id: str, refs: list[str]) -> list[str]:
    """Make `job_id` wait for each of `refs`. Refuses cycles and other rackets' jobs."""
    added: list[str] = []
    for ref in refs:
        dep = resolve(conn, racket_id, ref)
        if dep == job_id:
            raise ChainError("a task can't depend on itself")
        if job_id in upstream(conn, dep):
            raise ChainError(f"that would make a loop: {ref} already waits on this task")
        conn.execute(
            "INSERT OR IGNORE INTO job_deps (job_id, depends_on) VALUES (?, ?)", (job_id, dep)
        )
        added.append(dep)
    return added


def upstream(conn: sqlite3.Connection, job_id: str) -> set[str]:
    """Every job `job_id` waits on, directly or through others."""
    seen: set[str] = set()
    todo = [job_id]
    while todo:
        for (dep,) in conn.execute(
            "SELECT depends_on FROM job_deps WHERE job_id = ?", (todo.pop(),)
        ).fetchall():
            if dep not in seen:
                seen.add(dep)
                todo.append(dep)
    return seen


def deps(conn: sqlite3.Connection, job_id: str) -> list[sqlite3.Row]:
    """The jobs `job_id` depends on: id, seq, title, status."""
    return conn.execute(
        "SELECT j.id, j.seq, j.title, j.status FROM job_deps d JOIN jobs j ON j.id = d.depends_on "
        "WHERE d.job_id = ? ORDER BY j.seq",
        (job_id,),
    ).fetchall()


def dependents(conn: sqlite3.Connection, job_id: str) -> list[sqlite3.Row]:
    """The jobs waiting on `job_id`."""
    return conn.execute(
        "SELECT j.id, j.seq, j.title, j.status FROM job_deps d JOIN jobs j ON j.id = d.job_id "
        "WHERE d.depends_on = ? ORDER BY j.seq",
        (job_id,),
    ).fetchall()


def children(conn: sqlite3.Connection, job_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, seq, title, status FROM jobs WHERE parent_id = ? ORDER BY seq", (job_id,)
    ).fetchall()


def why_not_start(conn: sqlite3.Connection, job_id: str) -> str | None:
    """None if the job may start now; else what it waits on, e.g. 'waits on #3, #5'."""
    open_deps = [r for r in deps(conn, job_id) if r["status"] not in FINISHED]
    if open_deps:
        return "waits on " + ", ".join(f"#{r['seq']}" for r in open_deps)
    open_kids = [r for r in children(conn, job_id) if r["status"] not in FINISHED]
    if open_kids:
        return "split into " + ", ".join(f"#{r['seq']}" for r in open_kids) + "; those run instead"
    return None


def close_finished_parents(conn: sqlite3.Connection, racket_id: str) -> list[str]:
    """A split parent whose children are all finished (at least one done) is done too."""
    rows = conn.execute(
        "SELECT p.id FROM jobs p WHERE p.racket_id = ? AND p.status NOT IN ('done', 'cancelled') "
        "AND EXISTS (SELECT 1 FROM jobs c WHERE c.parent_id = p.id AND c.status = 'done') "
        "AND NOT EXISTS (SELECT 1 FROM jobs c WHERE c.parent_id = p.id "
        "AND c.status NOT IN ('done', 'cancelled'))",
        (racket_id,),
    ).fetchall()
    return [str(r[0]) for r in rows]
