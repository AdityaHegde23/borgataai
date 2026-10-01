"""What the agent gets back when a Capo hit finishes: result + deterministic vetting (§8.2.1).

The shell always runs vetting before the agent sees a result; the agent can't skip it.
The report is stored on the hit and ledgered; the job moves to `failed` if vetting failed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from borgata.capo import escalation
from borgata.capo import turf as turf_mod
from borgata.capo.dispatcher import allowed_paths_for
from borgata.consigliere.context import TickContext
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import kickups, ledger
from borgata.db import sitdowns as sitdowns_repo
from borgata.db.tx import transaction
from borgata.vetting.report import VettingReport
from borgata.vetting.runner import run_vetting


def hit_finished(ctx: TickContext, hit_id: str) -> bool:
    hit = hits_repo.get(ctx.conn, hit_id)
    return hit is not None and hit.status in ("succeeded", "failed", "timeout", "killed")


def review_hit(ctx: TickContext, hit_id: str) -> dict[str, Any]:
    hit = hits_repo.get(ctx.conn, hit_id)
    assert hit is not None and hit.job_id is not None
    job = jobs_repo.get(ctx.conn, hit.job_id)
    assert job is not None
    result = hit.result or {}
    structured = result.get("structured") or {}
    out: dict[str, Any] = {
        "hit": hit.id,
        "job": job.id,
        "status": hit.status,
        "exit_reason": hit.exit_reason,
        "crew": hit.crew,
        "commits": result.get("commits", 0),
        "summary": structured.get("summary"),
        "capo_status": structured.get("status"),
        "learnings": structured.get("learnings") or [],
        "vetting": None,
    }
    _keep_learnings(ctx, hit.id, out["learnings"])
    if hit.status != "succeeded" or not hit.turf_path or not Path(hit.turf_path, ".git").exists():
        _after_failure(ctx, job.id, out)
        return out
    t = turf_mod.for_job(ctx.racket, job, Path(hit.turf_path))
    report = vet(ctx, hit.id, job.id, t)
    out["vetting"] = {"passed": report.passed, "summary": report.summary()}
    out["diff_paths"] = turf_mod.diff_paths(t)
    if not report.passed:
        _after_failure(ctx, job.id, out)
    return out


def vet(ctx: TickContext, hit_id: str, job_id: str, t: turf_mod.Turf) -> VettingReport:
    """Run vetting on the turf's HEAD and record it on the hit (what `open_pr` checks),
    in the ledger, and on the job (`failed` if it didn't pass)."""
    report = run_vetting(
        ctx.racket,
        t.path,
        base=t.diff_base,
        branch=t.branch,
        allowed_paths=allowed_paths_for(ctx.settings, hit_id),
        registry=ctx.registry,
        settings=ctx.settings.vetting,
    )
    hit = hits_repo.get(ctx.conn, hit_id)
    result = dict(hit.result or {}) if hit else {}
    with transaction(ctx.conn):
        result["vetting"] = {**report.as_detail(), "summary": report.summary()}
        ctx.conn.execute(
            "UPDATE hits SET result = ? WHERE id = ?", (json.dumps(result, sort_keys=True), hit_id)
        )
        if not report.passed:
            jobs_repo.set_status(ctx.conn, job_id, "failed")
        ledger.write(
            ctx.conn,
            ctx.actor,
            "vetting_report",
            racket_id=ctx.racket.id,
            job_id=job_id,
            detail={"hit": hit_id, **report.as_detail()},
        )
        if not report.passed and any(s.name == "omerta" and not s.passed for s in report.steps):
            ledger.write(
                ctx.conn,
                ctx.actor,
                "omerta_finding",
                racket_id=ctx.racket.id,
                job_id=job_id,
                detail={"hit": hit_id, "where": "diff"},
            )
    return report


def _after_failure(ctx: TickContext, job_id: str, out: dict[str, Any]) -> None:
    """Escalation, in code (§10): tell the agent what's next; when both crews have had their
    tries, block the job and raise a sit-down so Don decides."""
    job = jobs_repo.get(ctx.conn, job_id)
    assert job is not None
    att = escalation.attempts(ctx.conn, job_id)
    v = escalation.verdict(
        att,
        ctx.racket,
        escalation.retries_local(ctx.racket, ctx.settings.limits.capo_retries_local),
    )
    nxt = {
        "any": "retry",
        "claude": "retry (on the Claude crew)",
        "exhausted": "blocked; Don decides",
    }[v]
    out["escalation"] = {
        "local_failed": att.local_failed,
        "claude_failed": att.claude_failed,
        "next": nxt,
    }
    if v != "exhausted" or job.status == "blocked":
        return
    if any(s.job_id == job_id for s in sitdowns_repo.open_for_racket(ctx.conn, ctx.racket.id)):
        return  # Don already has an open question about this job
    urgency = "high" if job.critical else "normal"
    with transaction(ctx.conn):
        jobs_repo.set_status(ctx.conn, job_id, "blocked")
        sitdown_id = sitdowns_repo.create(
            ctx.conn,
            racket_id=ctx.racket.id,
            job_id=job_id,
            thread_id=ctx.racket.id,
            question=f"'{job.title}' failed on the local and the Claude crew. How should we "
            "proceed?",
            options=["Retry with guidance (answer with it)", "Split the job", "Cancel the job"],
            context=(out.get("vetting") or {}).get("summary") or out.get("exit_reason"),
            urgency=urgency,
        )
        kickups.add(
            ctx.conn,
            ctx.racket.id,
            "blocked",
            f"{job.title}: escalation exhausted",
            urgency=urgency,
        )
        kickups.add(
            ctx.conn, ctx.racket.id, "sitdown_required", "A decision is needed.", urgency=urgency
        )
        ledger.write(
            ctx.conn,
            ctx.actor,
            "escalation_exhausted",
            racket_id=ctx.racket.id,
            job_id=job_id,
            detail={"sitdown": sitdown_id, "local": att.local_failed, "claude": att.claude_failed},
        )
    out["escalation"]["sitdown"] = sitdown_id


LEARNINGS_KEPT = 50


def _keep_learnings(ctx: TickContext, hit_id: str, learnings: list[str]) -> None:
    """Capo learnings go into the dossier by code (fact `capo_learnings`), newest first, so
    they survive even if the agent never writes them up. Omertà still applies."""
    if not learnings:
        return
    kept = ctx.dossier.read_fact("capo_learnings") or []
    fresh = [{"hit": hit_id, "text": str(t)[:500]} for t in learnings[:10]]
    try:
        ctx.dossier.set_fact("capo_learnings", (fresh + list(kept))[:LEARNINGS_KEPT])
    except Exception:  # a learning that fails Omertà is dropped, never stored
        with transaction(ctx.conn):
            ledger.write(
                ctx.conn,
                ctx.actor,
                "learnings_refused",
                racket_id=ctx.racket.id,
                detail={"hit": hit_id},
            )


def latest_vetting(ctx: TickContext, job_id: str) -> dict[str, Any] | None:
    """The newest vetting report recorded for a job (from its hits)."""
    rows = ctx.conn.execute(
        "SELECT result FROM hits WHERE job_id = ? AND role = 'capo' AND result IS NOT NULL "
        "ORDER BY ended_at DESC",
        (job_id,),
    ).fetchall()
    for row in rows:
        vetting = (json.loads(row["result"]) or {}).get("vetting")
        if vetting:
            return vetting
    return None
