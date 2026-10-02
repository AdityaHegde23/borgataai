"""Consigliere guards (§8.2.2). Enforced in code inside the tools, never by prompt.

Every check raises GuardError with a message the agent can act on; the tools node returns
it as the tool result and writes a ledger row.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import cast

from borgata import omerta_watch
from borgata.capo import crew_floor, escalation
from borgata.consigliere.context import TickContext
from borgata.db import chains
from borgata.db import jobs as jobs_repo
from borgata.db import sitdowns as sitdowns_repo
from borgata.models import CrewName, Job
from borgata.vetting.omerta import is_clean

MAX_NEW_JOBS_PER_TICK = 5
MAX_ATTEMPTS = 4
CONTRACT_CAP = 12_000
KICKUP_CAP = 500
QUESTION_CAP = 2_000
MAX_OPEN_SITDOWNS = 3


class GuardError(Exception):
    pass


def own_job(ctx: TickContext, job_id: str) -> Job:
    """The job must exist and belong to this racket (isolation)."""
    job = jobs_repo.get(ctx.conn, job_id)
    if job is None or job.racket_id != ctx.racket.id:
        raise GuardError(f"no job {job_id!r} in this racket")
    if job.status == "cancelled":
        raise GuardError(f"Don deleted job {job_id!r}: leave it alone and don't recreate it")
    return job


def may_start(ctx: TickContext, job: Job) -> None:
    """Chains, in code (D-043): a job waits for its dependencies and its open children."""
    if (why := chains.why_not_start(ctx.conn, job.id)) is not None:
        raise GuardError(f"#{job.seq} {why}")


def can_create_job(ctx: TickContext) -> None:
    if ctx.jobs_created >= MAX_NEW_JOBS_PER_TICK:
        raise GuardError(f"at most {MAX_NEW_JOBS_PER_TICK} new jobs per tick")


def not_critical_change(job: Job) -> None:
    if job.critical:
        raise GuardError("this job is marked critical by Don; its priority can't change")


def crew_for_hit(ctx: TickContext, job: Job, requested: CrewName) -> tuple[CrewName, CrewName]:
    """(crew, floor): the request is clamped up to the floor — escalation included — never
    below it (§10)."""
    floor_name, _ = escalation.effective_floor(
        ctx.conn, ctx.racket, job, ctx.trade, ctx.settings.limits.capo_retries_local
    )
    minimum = cast(CrewName, floor_name)
    return crew_floor.clamp(requested, minimum), minimum


def attempts_left(ctx: TickContext, job: Job) -> None:
    v = escalation.verdict(
        escalation.attempts(ctx.conn, job.id),
        ctx.racket,
        escalation.retries_local(ctx.racket, ctx.settings.limits.capo_retries_local),
    )
    if v == "exhausted":
        raise GuardError(
            "escalation is exhausted for this job (local and Claude attempts used up); "
            "mark_blocked and call_sitdown so Don decides"
        )
    if job.attempts >= MAX_ATTEMPTS * 2:
        raise GuardError(f"job has had {job.attempts} attempts; mark_blocked or ask Don")


def clean_text(ctx: TickContext, text: str, what: str, cap: int) -> str:
    if len(text) > cap:
        raise GuardError(f"{what} is too long ({len(text)} chars, cap {cap})")
    problem = omerta_watch.check(
        ctx.conn, text, actor=ctx.actor, where=what, racket_id=ctx.racket.id
    )
    if problem:
        raise GuardError(f"{what} refused: {problem}")
    return text


def allowed_globs(paths: list[str]) -> list[str]:
    for p in paths:
        pp = PurePosixPath(p)
        if pp.is_absolute() or ".." in pp.parts or p.startswith("~") or not p.strip():
            raise GuardError(f"allowed path {p!r} must be relative to the repo root")
    return paths


def repo_path(path: str) -> str:
    """A path inside the racket repo (tree path at the base branch)."""
    cleaned = path.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned.removeprefix("./")
    pp = PurePosixPath(cleaned or ".")
    if pp.is_absolute() or ".." in pp.parts or path.startswith("~"):
        raise GuardError("paths must be relative to the racket repo and stay inside it")
    return str(pp)


def sitdown_cleared(ctx: TickContext, job: Job, diff_paths: list[str]) -> None:
    """Trade sit-down triggers (e.g. schema changes) need Don's answered sit-down first."""
    reasons = ctx.trade.sitdown_triggers(job, diff_paths)
    if reasons and not sitdowns_repo.answered_for_job(ctx.conn, job.id):
        raise GuardError(
            "this change needs Don's decision before a PR (" + "; ".join(reasons) + "); "
            "call_sitdown for this job first"
        )


_SLUG = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,80}$")


def fact_key(key: str) -> str:
    if not _SLUG.match(key):
        raise GuardError("fact keys are short lowercase slugs")
    return key


def is_clean_safe(text: str) -> bool:
    return len(text) <= QUESTION_CAP * 3 and is_clean(text)


def no_repeat_sitdown(ctx: TickContext, job_id: str | None) -> None:
    """One open question per job (and one racket-wide), a few per racket: Don is asked once.
    A repeat is refused with the open question, so the agent waits instead of re-asking."""
    open_ = sitdowns_repo.open_for_racket(ctx.conn, ctx.racket.id)
    same = [s for s in open_ if s.job_id == job_id]
    if same:
        raise GuardError(
            f"Don hasn't answered sit-down {same[0].id} yet ({same[0].question[:160]!r}). "
            "Don't ask again: carry on with other work or end_tick and wait for his answer"
        )
    if len(open_) >= MAX_OPEN_SITDOWNS:
        raise GuardError(
            f"{len(open_)} sit-downs are already waiting for Don; wait for his answers first"
        )
