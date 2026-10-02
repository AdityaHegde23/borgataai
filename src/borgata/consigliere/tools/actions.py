"""Action tools: send Capos, retry, open PRs, block, sit-downs, dossier writes, kick-ups.

`call_sitdown` pauses the graph with `interrupt()` (`send_capo` did before D-043). On resume
LangGraph re-runs the tool, so both record what they started (keyed by the tool call id) and pick it
back up instead of starting it twice.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, cast

from langgraph.types import interrupt
from pydantic import BaseModel, Field

from borgata import automerge, gitident, tickets
from borgata.capo import turf as turf_mod
from borgata.capo.dispatcher import DispatchError, enqueue_capo, set_brief
from borgata.consigliere import guards, oldjobs, review
from borgata.consigliere.context import TickContext
from borgata.consigliere.review import latest_vetting
from borgata.consigliere.tools.base import (
    Tool,
    as_text,
    clear_pending,
    pending,
    set_pending,
)
from borgata.db import family, kickups, ledger, whispers
from borgata.db import jobs as jobs_repo
from borgata.db import sitdowns as sitdowns_repo
from borgata.db.tx import transaction
from borgata.models import CrewName, Job
from borgata.plugins.protocols import Front, PrUpdater
from borgata.recruiter import is_onboarding

# ------------------------------------------------------------------ send_capo / retry


class SendCapo(BaseModel):
    job_id: str
    contract: str = Field(description="Goal, acceptance criteria, relevant facts, how to verify")
    crew: Literal["local", "claude"] = Field(
        "local", description="Requested crew; code may raise it"
    )
    allowed_paths: list[str] = Field(default_factory=list, description="Globs the Capo may touch")


def send_capo(ctx: TickContext, a: SendCapo) -> str:
    """Start a Capo on a job and carry on (D-043): independent jobs run side by side. The
    result is reviewed (vetting) at a later muster."""
    return _dispatch(ctx, a)


def _dispatch(ctx: TickContext, a: SendCapo, *, resume_from: str | None = None) -> str:
    """`resume_from`: the previous hit, whose Claude Code session the retry continues if the
    crew is unchanged (§8.3)."""
    p = pending(ctx)
    if p and p.get("kind") == "capo" and p.get("call") == ctx.current_call_id:
        # A tick from before D-043 paused here; its result arrives as the resume value.
        result: dict[str, Any] = interrupt({"kind": "capo", "hit": p["hit"]})
        with transaction(ctx.conn):
            clear_pending(ctx)
        return as_text(result)
    job = guards.own_job(ctx, a.job_id)
    guards.attempts_left(ctx, job)
    guards.may_start(ctx, job)
    busy = ctx.conn.execute(
        "SELECT id FROM hits WHERE job_id = ? AND role = 'capo' "
        "AND status IN ('queued', 'running')",
        (job.id,),
    ).fetchone()
    if busy is not None:
        raise guards.GuardError(f"#{job.seq} already has a Capo ({busy['id']}); wait for it")
    guards.clean_text(ctx, a.contract, "contract", guards.CONTRACT_CAP)
    allowed = guards.allowed_globs(a.allowed_paths)
    if job.status in ("failed", "blocked"):
        raise guards.GuardError(f"job is {job.status}; use retry (or mark_blocked)")
    crew, floor = guards.crew_for_hit(ctx, job, cast(CrewName, a.crew))
    try:
        queued = enqueue_capo(ctx.conn, ctx.settings, ctx.registry, job.id, crew, actor=ctx.actor)
    except DispatchError as exc:
        raise guards.GuardError(str(exc)) from exc
    session = _resumable_session(ctx, resume_from, queued.crew)
    contract = a.contract
    if not session:  # a fresh Capo gets the closest past changes (§12); a resumed one has them
        examples = oldjobs.for_contract(ctx, job.title, job.description or "")
        if examples and examples not in contract:
            contract = f"{contract}\n\n{examples}"
    set_brief(ctx.settings, queued.hit_id, contract, allowed, resume_session=session)
    lane = "starts now" if queued.crew == "claude" else "queued for the local crew"
    return (
        f"Capo {queued.hit_id} sent for #{job.seq} ({queued.crew} crew, floor {floor}; {lane}). "
        "Carry on with other jobs: its result is reviewed at a later muster."
    )


class Retry(BaseModel):
    job_id: str
    feedback: str = Field(description="What went wrong (e.g. the vetting output) and what to fix")
    crew: Literal["local", "claude"] = "local"


def retry(ctx: TickContext, a: Retry) -> str:
    p = pending(ctx)
    resumed = p and p.get("kind") == "capo" and p.get("call") == ctx.current_call_id
    job = guards.own_job(ctx, a.job_id)
    if not resumed:
        guards.attempts_left(ctx, job)
        if job.status not in ("failed", "vetting", "ready", "backlog"):
            raise guards.GuardError(f"job is {job.status}; nothing to retry")
        with transaction(ctx.conn):
            jobs_repo.set_status(ctx.conn, job.id, "ready")
            ledger.write(ctx.conn, ctx.actor, "job_retry", racket_id=ctx.racket.id, job_id=job.id)
    last = ctx.conn.execute(
        "SELECT id FROM hits WHERE job_id = ? AND role = 'capo' AND ended_at IS NOT NULL "
        "ORDER BY ended_at DESC LIMIT 1",
        (job.id,),
    ).fetchone()
    feedback = (
        "The last attempt did not pass. Fix it and commit.\n\n"
        f"## Feedback\n\n{a.feedback}\n\n## The job\n\n{job.description or job.title}"
    )
    return _dispatch(
        ctx,
        SendCapo(job_id=job.id, contract=feedback[: guards.CONTRACT_CAP], crew=a.crew),
        resume_from=last["id"] if last else None,
    )


def _resumable_session(ctx: TickContext, hit_id: str | None, crew: str) -> str | None:
    if not hit_id:
        return None
    row = ctx.conn.execute("SELECT crew, session_id FROM hits WHERE id = ?", (hit_id,)).fetchone()
    if row is None or not row["session_id"] or row["crew"] != crew:
        return None  # a new crew starts cold: sessions don't carry across models
    return str(row["session_id"])


# ------------------------------------------------------------------ open_pr / mark_blocked


class OpenPr(BaseModel):
    job_id: str
    title: str = Field(max_length=120)
    body: str = Field(max_length=8000)


def open_pr(ctx: TickContext, a: OpenPr) -> str:
    """Push the job branch and open a PR — only if vetting passed on the branch's HEAD.

    With an `origin`, the branch is first rebased onto a fresh `origin/<base>` if it fell
    behind, and vetting runs again on the new HEAD (D-026). A job whose PR is still open
    (changes were requested) pushes to that PR instead of opening another (D-027).
    """
    job = guards.own_job(ctx, a.job_id)
    if job.status != "vetting":
        raise guards.GuardError(f"job is {job.status}; a PR needs a finished, vetted hit")
    hit = ctx.conn.execute(
        "SELECT id, turf_path FROM hits WHERE job_id = ? AND role = 'capo' "
        "AND status = 'succeeded' ORDER BY ended_at DESC LIMIT 1",
        (job.id,),
    ).fetchone()
    if hit is None or not hit["turf_path"]:
        raise guards.GuardError("no finished hit with a turf for this job")
    t = turf_mod.for_job(ctx.racket, job, Path(hit["turf_path"]))
    _vetted_on_head(ctx, job.id, t)
    prefix = str(ctx.racket.settings.get("git", {}).get("branch_prefix", "agent/"))
    if not t.branch.startswith(prefix) or t.branch == t.base:
        raise guards.GuardError("job branches must use the racket's agent prefix")
    title = tickets.pr_title(job.ticket, a.title)
    guards.clean_text(ctx, title + "\n" + a.body, "PR text", 8200)
    if _freshen(ctx, job.id, hit["id"], t):
        _vetted_on_head(ctx, job.id, t)  # the same guard, on the rebased HEAD
    guards.sitdown_cleared(ctx, job, turf_mod.diff_paths(t))
    front = cast(Front, ctx.registry.get("fronts", ctx.racket.front))
    existing = _open_pr_url(front, job.pr_url)
    try:
        if existing and isinstance(front, PrUpdater):
            url = front.update_pr(t.path, t.branch, t.base, existing)
        else:
            url = front.open_pr(t.path, t.branch, t.base, title, a.body)
    except Exception as exc:
        raise guards.GuardError(f"the front couldn't open the PR: {exc}") from exc
    action = "pr_updated" if existing and url == existing else "pr_opened"
    with transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE jobs SET status = 'in_review', pr_url = ?, updated_at = strftime("
            "'%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
            (url, job.id),
        )
        ledger.write(
            ctx.conn,
            ctx.actor,
            action,
            racket_id=ctx.racket.id,
            job_id=job.id,
            detail={"url": url, "branch": t.branch},
        )
    opened = f"{'updated' if action == 'pr_updated' else 'opened'} {url}"
    merge = automerge.try_merge(
        ctx.conn,
        ctx.racket,
        job,
        branch=t.branch,
        target=t.base,
        turf_root=ctx.settings.turf_root,
    )
    if merge.merged:
        return f"{opened}; merged into {t.base} ({merge.detail}): the job is done"
    with transaction(ctx.conn):  # the review page says why Borgata didn't merge it (D-050)
        family.put(ctx.conn, f"merge_wait:{job.id}", merge.detail)
    return f"{opened}; waiting for Don to merge ({merge.detail})"


def _vetted_on_head(ctx: TickContext, job_id: str, t: turf_mod.Turf) -> None:
    vetting = latest_vetting(ctx, job_id)
    if not vetting or not vetting.get("passed"):
        raise guards.GuardError("vetting has not passed for this job; retry or mark_blocked")
    if vetting.get("head_sha") != turf_mod.head_sha(t):
        raise guards.GuardError("the branch moved since vetting; vetting must pass on HEAD")


def _freshen(ctx: TickContext, job_id: str, hit_id: str, t: turf_mod.Turf) -> bool:
    """Fetch the base and rebase the job branch onto it if it's behind; vet the result.

    True if the branch was rebased (and passed vetting again). Local rackets rebase onto
    their local base (D-049: work merged meanwhile otherwise makes every later review
    conflict). A conflict aborts the rebase and refuses the PR."""
    repo = ctx.racket.racket_path
    if turf_mod.has_origin(repo):
        turf_mod.fetch_base(repo, t.base)  # a failed fetch is logged; we use what we have
    if not turf_mod.behind(t):
        return False
    try:
        identity = gitident.identity_env(ctx.racket)
    except gitident.IdentityError as exc:
        raise guards.GuardError(str(exc)) from exc
    before = turf_mod.head_sha(t)
    result = turf_mod.rebase(t, identity)
    with transaction(ctx.conn):
        ledger.write(
            ctx.conn,
            ctx.actor,
            "branch_rebased" if result.ok else "rebase_conflict",
            racket_id=ctx.racket.id,
            job_id=job_id,
            detail={"onto": t.diff_base, "from": before, "conflicts": result.conflicts[:50]},
        )
    if not result.ok:
        files = ", ".join(result.conflicts[:20]) or "(see the rebase output)"
        raise guards.GuardError(
            f"{t.branch} is behind {t.diff_base} and rebasing it conflicts in: {files}. "
            "The rebase was aborted. Retry the job with this as feedback: rebase onto "
            f"{t.diff_base}, resolve the conflicts in those files, and commit."
        )
    report = review.vet(ctx, hit_id, job_id, t)
    if not report.passed:
        raise guards.GuardError(
            f"after rebasing onto {t.diff_base}, vetting failed: {report.summary()[:1500]}. "
            "Retry with this as feedback."
        )
    return True


def _open_pr_url(front: Front, pr_url: str | None) -> str | None:
    """The job's PR URL if that PR is still open (changes requested), else None."""
    if not pr_url:
        return None
    try:
        state = front.pr_state(pr_url)
    except Exception as exc:
        raise guards.GuardError(f"couldn't check the job's existing PR {pr_url}: {exc}") from exc
    return pr_url if state.state in ("open", "changes_requested") else None


class MarkBlocked(BaseModel):
    job_id: str
    reason: str = Field(max_length=500)


def mark_blocked(ctx: TickContext, a: MarkBlocked) -> str:
    job = guards.own_job(ctx, a.job_id)
    guards.clean_text(ctx, a.reason, "reason", 500)
    with transaction(ctx.conn):
        jobs_repo.set_status(ctx.conn, job.id, "blocked")
        kickups.add(
            ctx.conn,
            ctx.racket.id,
            "blocked",
            f"{job.title}: {a.reason}",
            urgency="high" if job.critical else "normal",
            metrics={"job_id": job.id},  # the Books show the reason on the task (D-040)
        )
        ledger.write(ctx.conn, ctx.actor, "job_blocked", racket_id=ctx.racket.id, job_id=job.id)
    return f"{job.id} blocked"


class DropJob(BaseModel):
    job_id: str
    reason: str = Field(max_length=500)


def drop_job(ctx: TickContext, a: DropJob) -> str:
    """Close a job you created that is obsolete or replaced. Don's own jobs are his to
    delete: for those, mark_blocked with the reason (he sees it on the task)."""
    job = guards.own_job(ctx, a.job_id)
    if job.source == "don":
        raise guards.GuardError(
            "Don added this job; only he deletes it. mark_blocked with the reason instead"
        )
    guards.clean_text(ctx, a.reason, "reason", 500)
    with transaction(ctx.conn):
        jobs_repo.set_status(ctx.conn, job.id, "cancelled")
        kickups.add(
            ctx.conn,
            ctx.racket.id,
            "progress",
            f"Dropped {job.title}: {a.reason}",
            metrics={"job_id": job.id},
        )
        ledger.write(ctx.conn, ctx.actor, "job_dropped", racket_id=ctx.racket.id, job_id=job.id)
    return f"{job.id} dropped"


# ------------------------------------------------------------------ sit-downs


class CallSitdown(BaseModel):
    question: str
    options: list[str] = Field(default_factory=list, max_length=6)
    context: str = ""
    urgency: Literal["low", "normal", "high"] = "normal"
    job_id: str | None = None
    wait: bool = True  # False: ask and carry on; the answer arrives at a later muster


def call_sitdown(ctx: TickContext, a: CallSitdown) -> str:
    """Ask Don. By default pause until he answers; with wait=false, carry on."""
    job = guards.own_job(ctx, a.job_id) if a.job_id and not _resuming(ctx) else None
    if job is not None and is_onboarding(job):
        a = a.model_copy(update={"wait": False})  # D-038: onboarding never blocks the racket
    if not a.wait or ctx.no_pause:
        return _ask_without_waiting(ctx, a, job)
    p = pending(ctx)
    if p and p.get("kind") == "sitdown" and p.get("call") == ctx.current_call_id:
        sitdown_id = p["sitdown"]
    else:
        job = guards.own_job(ctx, a.job_id) if a.job_id else None
        guards.no_repeat_sitdown(ctx, job.id if job else None)
        guards.clean_text(
            ctx,
            a.question + "\n" + a.context + "\n" + "\n".join(a.options),
            "sit-down",
            guards.QUESTION_CAP * 3,
        )
        with transaction(ctx.conn):
            sitdown_id = sitdowns_repo.create(
                ctx.conn,
                racket_id=ctx.racket.id,
                job_id=job.id if job else None,
                thread_id=ctx.racket.id,
                question=a.question,
                options=a.options,
                context=a.context or None,
                urgency=a.urgency,
            )
            if job:
                jobs_repo.set_status(ctx.conn, job.id, "sitdown")
            # The Underboss sees only that a decision is needed, and how urgent (§3.2).
            kickups.add(
                ctx.conn,
                ctx.racket.id,
                "sitdown_required",
                "A decision is needed.",
                urgency=a.urgency,
            )
            ledger.write(
                ctx.conn,
                ctx.actor,
                "sitdown_called",
                racket_id=ctx.racket.id,
                job_id=job.id if job else None,
                detail={"sitdown": sitdown_id},
            )
            set_pending(
                ctx,
                {
                    "kind": "sitdown",
                    "call": ctx.current_call_id,
                    "sitdown": sitdown_id,
                    "job": job.id if job else None,
                },
            )
    answer: str = interrupt({"kind": "sitdown", "sitdown": sitdown_id})
    with transaction(ctx.conn):
        clear_pending(ctx)
        sd = sitdowns_repo.get(ctx.conn, sitdown_id)
        if sd and sd.job_id:
            jobs_repo.set_status(ctx.conn, sd.job_id, "ready")
    if guards.is_clean_safe(answer):
        ctx.dossier.set_fact(f"sitdown:{sitdown_id}", {"answer": answer})
    return f"Don answered: {answer}"


def _resuming(ctx: TickContext) -> bool:
    p = pending(ctx)
    return bool(p and p.get("kind") == "sitdown" and p.get("call") == ctx.current_call_id)


def _ask_without_waiting(ctx: TickContext, a: CallSitdown, job: Job | None) -> str:
    guards.no_repeat_sitdown(ctx, job.id if job else None)
    guards.clean_text(
        ctx,
        a.question + "\n" + a.context + "\n" + "\n".join(a.options),
        "sit-down",
        guards.QUESTION_CAP * 3,
    )
    with transaction(ctx.conn):
        sitdown_id = sitdowns_repo.create(
            ctx.conn,
            racket_id=ctx.racket.id,
            job_id=job.id if job else None,
            thread_id=sitdowns_repo.NO_WAIT_THREAD,
            question=a.question,
            options=a.options,
            context=a.context or None,
            urgency=a.urgency,
        )
        kickups.add(
            ctx.conn, ctx.racket.id, "sitdown_required", "A question for Don.", urgency=a.urgency
        )
        ledger.write(
            ctx.conn,
            ctx.actor,
            "sitdown_called",
            racket_id=ctx.racket.id,
            job_id=job.id if job else None,
            detail={"sitdown": sitdown_id, "wait": False},
        )
    return f"asked Don ({sitdown_id}); carry on, his answer will be in a later muster"


# ------------------------------------------------------------------ dossier writes


class UpdatePage(BaseModel):
    page: str = Field(description="Slug, e.g. context, architecture, modules/billing")
    content: str = Field(description="Markdown body; link pages with [[page]]")
    sources: list[str] = Field(
        min_length=1, description="raw/<file>, commit sha, hit or sit-down id"
    )
    kind: str = Field(description="One word: context, module, domain, decision, gotcha, experiment")
    summary: str = Field(max_length=200, description="One line for the index")


def update_page(ctx: TickContext, a: UpdatePage) -> str:
    r = ctx.dossier.update_page(a.page, a.content, a.sources, kind=a.kind, summary=a.summary)
    note = f"; links to missing pages: {', '.join(r.broken_links)}" if r.broken_links else ""
    return f"{'created' if r.created else 'updated'} {r.page} ({r.tokens} tokens){note}"


class SetFact(BaseModel):
    key: str
    value: Any


def set_fact(ctx: TickContext, a: SetFact) -> str:
    ctx.dossier.set_fact(guards.fact_key(a.key), a.value)
    return f"fact {a.key} set"


# ------------------------------------------------------------------ kick-ups / end


class KickUp(BaseModel):
    kind: Literal["progress", "blocked", "done", "risk", "daily"]
    summary: str = Field(max_length=guards.KICKUP_CAP)
    urgency: Literal["low", "normal", "high"] = "normal"


def kick_up(ctx: TickContext, a: KickUp) -> str:
    guards.clean_text(ctx, a.summary, "kick-up", guards.KICKUP_CAP)
    with transaction(ctx.conn):
        kickups.add(ctx.conn, ctx.racket.id, a.kind, a.summary, urgency=a.urgency)
        whispers.add(ctx.conn, "kickup", racket_id=ctx.racket.id, payload={"kind": a.kind})
    return "kicked up"


class EndTick(BaseModel):
    summary: str = Field(max_length=500)


def end_tick(ctx: TickContext, a: EndTick) -> str:
    return "tick ended"


TOOLS = [
    Tool(
        "send_capo",
        "Send a Capo to do a job; returns its result and the vetting report.",
        SendCapo,
        send_capo,
    ),
    Tool("retry", "Send the Capo again on a failed job, with feedback.", Retry, retry),
    Tool("open_pr", "Push the branch and open a PR (vetting must have passed).", OpenPr, open_pr),
    Tool(
        "mark_blocked",
        "Stop on a job that needs Don, with the reason he'll see on it.",
        MarkBlocked,
        mark_blocked,
    ),
    Tool(
        "drop_job",
        "Close a job you created that is obsolete or replaced (not Don's jobs).",
        DropJob,
        drop_job,
    ),
    Tool(
        "call_sitdown",
        "Ask Don a question, in short markdown: one line of context, then each question on "
        "its own numbered line; options are short labels. wait=true (default) pauses this "
        "racket until he answers; "
        "wait=false asks and carries on, and his answer shows up in a later muster. "
        "One open question per job: batch several as a numbered list.",
        CallSitdown,
        call_sitdown,
    ),
    Tool(
        "update_page",
        "Write or replace a wiki page (small; cite sources).",
        UpdatePage,
        update_page,
    ),
    Tool("set_fact", "Record a structured fact.", SetFact, set_fact),
    Tool("kick_up", "Report up to the Underboss (short, no secrets).", KickUp, kick_up),
    Tool("end_tick", "Finish this tick with a one-line summary.", EndTick, end_tick),
]
