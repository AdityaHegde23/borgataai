"""Job tools: list, read, create, prioritise. All confined to this racket."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from borgata import tickets
from borgata.consigliere import guards
from borgata.consigliere.context import TickContext
from borgata.consigliere.tools.base import Tool, as_text
from borgata.db import chains, ledger, whispers
from borgata.db import jobs as jobs_repo
from borgata.db.tx import transaction

Status = Literal[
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


class ListJobs(BaseModel):
    status: Status | None = Field(None, description="Only jobs in this status")


def list_jobs(ctx: TickContext, a: ListJobs) -> str:
    jobs = jobs_repo.list_for_racket(ctx.conn, ctx.racket.id, a.status)
    return as_text(
        [
            {
                "id": j.id,
                "title": j.title,
                "status": j.status,
                "priority": j.priority,
                "critical": j.critical,
                "attempts": j.attempts,
            }
            for j in jobs
        ]
        or "no jobs"
    )


class ReadJob(BaseModel):
    job_id: str


def read_job(ctx: TickContext, a: ReadJob) -> str:
    job = guards.own_job(ctx, a.job_id)
    hits = ctx.conn.execute(
        "SELECT id, crew, status, exit_reason, result FROM hits WHERE job_id = ? "
        "AND role = 'capo' ORDER BY rowid DESC LIMIT 5",
        (job.id,),
    ).fetchall()
    past = []
    for h in hits:
        result = json.loads(h["result"]) if h["result"] else {}
        structured = result.get("structured") or {}
        vetting = result.get("vetting") or {}
        past.append(
            {
                "hit": h["id"],
                "crew": h["crew"],
                "status": h["status"],
                "reason": h["exit_reason"],
                "summary": structured.get("summary"),
                "vetting_passed": vetting.get("passed"),
            }
        )
    feedback = ctx.conn.execute(
        "SELECT value FROM family WHERE key = ?", (f"pr_feedback:{job.id}",)
    ).fetchone()
    return as_text(
        {
            "id": job.id,
            "title": job.title,
            "description": job.description,
            "status": job.status,
            "priority": job.priority,
            "critical": job.critical,
            "attempts": job.attempts,
            "branch": job.branch,
            "pr_url": job.pr_url,
            "source": job.source,
            "recent_hits": past,
            "pr_feedback": feedback["value"] if feedback else None,
        }
    )


class CreateJob(BaseModel):
    title: str = Field(max_length=200)
    description: str = Field("", max_length=4000)
    parent_id: str | None = None
    priority: int = Field(3, ge=1, le=5)
    ticket: str | None = Field(None, description="Outside reference, e.g. PROJ-123 or #45")
    depends_on: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Jobs that must finish first: ids or serial numbers like '#3'",
    )


def create_job(ctx: TickContext, a: CreateJob) -> str:
    guards.can_create_job(ctx)
    if a.parent_id:
        guards.own_job(ctx, a.parent_id)
    guards.clean_text(ctx, a.title + "\n" + a.description, "job text", 4200)
    try:
        ticket = tickets.clean(a.ticket)
    except tickets.TicketError as exc:
        raise guards.GuardError(str(exc)) from exc
    with transaction(ctx.conn):
        job = jobs_repo.create(
            ctx.conn,
            ctx.racket.id,
            a.title,
            description=a.description,
            source="consigliere",
            priority=a.priority,
            parent_id=a.parent_id,
            ticket=ticket,
        )
        try:
            chains.add_deps(ctx.conn, job.id, ctx.racket.id, a.depends_on)
        except chains.ChainError as exc:
            raise guards.GuardError(str(exc)) from exc
        ledger.write(ctx.conn, ctx.actor, "job_created", racket_id=ctx.racket.id, job_id=job.id)
        whispers.add(ctx.conn, "job_added", racket_id=ctx.racket.id, job_id=job.id)
    ctx.jobs_created += 1
    created = jobs_repo.get(ctx.conn, job.id)
    return f"created #{created.seq if created else '?'} ({job.id})"


class LinkJobs(BaseModel):
    job_id: str
    depends_on: list[str] = Field(
        min_length=1, max_length=10, description="Jobs that must finish first: ids or '#3'"
    )


def link_jobs(ctx: TickContext, a: LinkJobs) -> str:
    """Make an existing job wait for others (D-043)."""
    job = guards.own_job(ctx, a.job_id)
    with transaction(ctx.conn):
        try:
            added = chains.add_deps(ctx.conn, job.id, ctx.racket.id, a.depends_on)
        except chains.ChainError as exc:
            raise guards.GuardError(str(exc)) from exc
        ledger.write(
            ctx.conn,
            ctx.actor,
            "job_linked",
            racket_id=ctx.racket.id,
            job_id=job.id,
            detail={"depends_on": added},
        )
    return f"#{job.seq} now {chains.why_not_start(ctx.conn, job.id) or 'can start'}"


class SetJobPriority(BaseModel):
    job_id: str
    priority: int = Field(ge=1, le=5)


def set_job_priority(ctx: TickContext, a: SetJobPriority) -> str:
    job = guards.own_job(ctx, a.job_id)
    guards.not_critical_change(job)
    with transaction(ctx.conn):
        ctx.conn.execute("UPDATE jobs SET priority = ? WHERE id = ?", (a.priority, job.id))
        ledger.write(
            ctx.conn,
            ctx.actor,
            "job_reprioritised",
            racket_id=ctx.racket.id,
            job_id=job.id,
            detail={"priority": a.priority},
        )
    return f"{job.id} priority {a.priority}"


TOOLS = [
    Tool("list_jobs", "List this racket's jobs, optionally by status.", ListJobs, list_jobs),
    Tool("read_job", "A job's details, recent hits, vetting and PR feedback.", ReadJob, read_job),
    Tool(
        "create_job",
        "Add or split a job (max 5 per tick). parent_id splits a job: the parent then waits "
        "for its children. depends_on lists jobs that must finish first.",
        CreateJob,
        create_job,
    ),
    Tool(
        "link_jobs",
        "Make an existing job wait until other jobs finish (dependencies).",
        LinkJobs,
        link_jobs,
    ),
    Tool(
        "set_job_priority",
        "Reorder a job (1 = highest). Not for Don's critical jobs.",
        SetJobPriority,
        set_job_priority,
    ),
]
