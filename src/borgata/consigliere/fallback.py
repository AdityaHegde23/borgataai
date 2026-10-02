"""Deterministic fallback policy (§8.2.4): used when the model is down or keeps returning
invalid tool calls. Same tools, same guards — only the choices are fixed:

1. A job whose vetting passed and has no PR → open the PR.
2. Then every open job that may start (no unfinished dependencies or children, D-043), in
   priority order: failed ones are retried with the vetting summary as feedback, fresh ones
   sent at the floor crew with the job text as the contract. They run side by side; results
   are reviewed at a later muster.
3. Escalation per §10 happens in that review; when it runs out, the job is blocked and Don
   is asked.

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
        job = guards.own_job(ctx, p["job"])  # a tick from before D-043 still waits on it
        return _send_and_follow_up(ctx, job, str(p["call"]))
    done: list[str] = []
    for job in _open_jobs(ctx):
        if job.status == "vetting" and (latest_vetting(ctx, job.id) or {}).get("passed"):
            done.append(_open_pr(ctx, job))
    for job in _open_jobs(ctx):  # every job that may start, side by side (D-043)
        if job.status in ("backlog", "ready", "failed"):
            done.append(_send_and_follow_up(ctx, job, f"{_PREFIX}{job.id}:{job.attempts}"))
    started = [d for d in done if not d.startswith("could not send")]
    return "; ".join(started) if started else "nothing to do"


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
    if not text.startswith("{"):  # sent; the result is reviewed at a later muster
        return text
    result: dict[str, Any] = json.loads(text)
    fresh = jobs_repo.get(ctx.conn, job.id)
    assert fresh is not None
    if (result.get("vetting") or {}).get("passed"):
        return _open_pr(ctx, fresh)
    if fresh.status == "blocked":  # the review step ran out of escalation and asked Don
        return f"{job.id} blocked; waiting for Don"
    return f"{job.id} failed; will retry next tick"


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
