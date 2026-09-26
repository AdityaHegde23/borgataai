"""What the agent gets back when a Capo hit finishes: result + deterministic vetting (§8.2.1).

The shell always runs vetting before the agent sees a result; the agent can't skip it.
The report is stored on the hit and ledgered; the job moves to `failed` if vetting failed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from borgata.capo import turf as turf_mod
from borgata.capo.dispatcher import allowed_paths_for
from borgata.consigliere.context import TickContext
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import ledger
from borgata.db.tx import transaction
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
        return out
    base = str(ctx.racket.settings.get("git", {}).get("base_branch", "main"))
    branch = turf_mod.branch_for(ctx.racket, job)
    t = turf_mod.Turf(Path(hit.turf_path), branch, base)
    report = run_vetting(
        ctx.racket,
        t.path,
        base=base,
        branch=branch,
        allowed_paths=allowed_paths_for(ctx.settings, hit.id),
        registry=ctx.registry,
        settings=ctx.settings.vetting,
    )
    out["vetting"] = {"passed": report.passed, "summary": report.summary()}
    out["diff_paths"] = turf_mod.diff_paths(t)
    with transaction(ctx.conn):
        result["vetting"] = {**report.as_detail(), "summary": report.summary()}
        ctx.conn.execute(
            "UPDATE hits SET result = ? WHERE id = ?", (json.dumps(result, sort_keys=True), hit.id)
        )
        if not report.passed:
            jobs_repo.set_status(ctx.conn, job.id, "failed")
        ledger.write(
            ctx.conn,
            ctx.actor,
            "vetting_report",
            racket_id=ctx.racket.id,
            job_id=job.id,
            detail={"hit": hit.id, **report.as_detail()},
        )
        if not report.passed and any(s.name == "omerta" and not s.passed for s in report.steps):
            ledger.write(
                ctx.conn,
                ctx.actor,
                "omerta_finding",
                racket_id=ctx.racket.id,
                job_id=job.id,
                detail={"hit": hit.id, "where": "diff"},
            )
    return out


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
