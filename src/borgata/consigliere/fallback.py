"""Deterministic fallback policy (§8.2.4): used when the model is down or keeps returning
invalid tool calls. Same tools, same guards — only the choices are fixed:

1. A job whose vetting passed and has no PR → open the PR.
2. Otherwise the highest-priority open job (priority → deadline → age): failed ones are
   retried with the vetting summary as feedback, fresh ones sent at the floor crew with the
   job text as the contract. The graph pauses there until the Capo is back.
3. On resume: vetting passed → open the PR; failed → leave it for the next tick's retry,
   or mark it blocked once attempts run out.

Re-running this node on resume must pick the same job, so the choice is keyed off the
pending record the Capo call left.
"""

from __future__ import annotations

import json
from typing import Any

from borgata.consigliere import guards
from borgata.consigliere.context import TickContext
from borgata.consigliere.review import latest_vetting
from borgata.consigliere.tools import actions
from borgata.consigliere.tools.base import pending
from borgata.db import jobs as jobs_repo
from borgata.models import Job

_PREFIX = "fallback:"


def run(ctx: TickContext) -> str:
    ctx.fallback = True
    p = pending(ctx)
    if p and p.get("kind") == "capo" and str(p.get("call", "")).startswith(_PREFIX):
        job = guards.own_job(ctx, p["job"])
        return _send_and_follow_up(ctx, job, str(p["call"]))
    for job in _open_jobs(ctx):
        if job.status == "vetting" and (latest_vetting(ctx, job.id) or {}).get("passed"):
            return _open_pr(ctx, job)
    for job in _open_jobs(ctx):
        if job.status in ("backlog", "ready") or (
            job.status == "failed" and job.attempts < guards.MAX_ATTEMPTS
        ):
            return _send_and_follow_up(ctx, job, f"{_PREFIX}{job.id}:{job.attempts}")
        if job.status == "failed":
            actions.mark_blocked(
                ctx, actions.MarkBlocked(job_id=job.id, reason="attempts exhausted (fallback)")
            )
            return f"blocked {job.id}"
    return "nothing to do"


def _send_and_follow_up(ctx: TickContext, job: Job, call_id: str) -> str:
    ctx.current_call_id = call_id
    crew, _ = guards.crew_for_hit(ctx, job, "local")
    try:
        if job.status == "failed":
            feedback = (latest_vetting(ctx, job.id) or {}).get(
                "summary"
            ) or "The last attempt failed."
            text = actions.retry(ctx, actions.Retry(job_id=job.id, feedback=feedback, crew=crew))
        else:
            text = actions.send_capo(
                ctx,
                actions.SendCapo(job_id=job.id, contract=job.description or job.title, crew=crew),
            )
    except guards.GuardError as exc:
        return f"could not send {job.id}: {exc}"
    result: dict[str, Any] = json.loads(text) if text.startswith("{") else {}
    fresh = jobs_repo.get(ctx.conn, job.id)
    assert fresh is not None
    if (result.get("vetting") or {}).get("passed"):
        return _open_pr(ctx, fresh)
    if fresh.attempts >= guards.MAX_ATTEMPTS:
        actions.mark_blocked(
            ctx, actions.MarkBlocked(job_id=job.id, reason="attempts exhausted (fallback)")
        )
        return f"blocked {job.id}"
    return f"{job.id} failed vetting; will retry next tick"


def _open_pr(ctx: TickContext, job: Job) -> str:
    try:
        return actions.open_pr(
            ctx,
            actions.OpenPr(
                job_id=job.id,
                title=job.title[:120],
                body=f"{job.description or job.title}\n\nOpened by Borgata's deterministic "
                f"fallback after vetting passed. Job `{job.id}`.",
            ),
        )
    except guards.GuardError as exc:
        return f"PR for {job.id} not opened: {exc}"


def _open_jobs(ctx: TickContext) -> list[Job]:
    jobs = [
        j
        for j in jobs_repo.list_for_racket(ctx.conn, ctx.racket.id)
        if j.status in ("backlog", "ready", "failed", "vetting")
    ]
    return sorted(jobs, key=lambda j: (j.priority, ctx.racket.deadline or "9999", j.created_at))
