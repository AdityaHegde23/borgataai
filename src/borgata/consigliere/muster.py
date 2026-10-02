"""Muster: the compact situation brief that opens every tick (§8.2). Deterministic.

Context, dossier and code come in through tools; the brief only says where things stand:
jobs, recent hits, Underboss orders, PR feedback and the dossier's index.
"""

from __future__ import annotations

import json
from typing import Any, cast

from borgata.clock import now_iso
from borgata.consigliere import oldjobs
from borgata.consigliere.context import TickContext
from borgata.consigliere.guards import is_clean_safe
from borgata.consigliere.review import latest_vetting, review_hit
from borgata.consigliere.tools.base import pending
from borgata.db import chains, family
from borgata.db import jobs as jobs_repo
from borgata.db.sitdowns import NO_WAIT_THREAD
from borgata.db.tx import transaction
from borgata.models import Job

INDEX_CAP = 3000
MAX_JOBS = 30


def brief(ctx: TickContext) -> str:
    r = ctx.racket
    ctx.dossier.sync()  # pick up Don's hand edits and uploads before anything reads the wiki
    oldjobs.refresh_index(ctx)  # new commits on the base branch become searchable
    lines = [
        f"Racket: {r.name} ({r.id}) · priority {r.priority} · trade {r.trade} · "
        f"Capo crew {r.crew}{' · deadline ' + r.deadline if r.deadline else ''}",
        f"Budget this tick: {ctx.budget.steps} tool calls.",
        "",
    ]
    answers = take_answers(ctx)
    if answers:
        lines += ["Don answered your questions (update the wiki and jobs to match):"]
        lines += [f"- {a['question'][:300]}\n  Don: {a['answer']}" for a in answers] + [""]
    dismissed = take_dismissed(ctx)
    if dismissed:
        lines += ["Don dismissed these questions without answering. Don't ask them again:"]
        lines += [f"- {q[:300]}" for q in dismissed] + [""]
    orders = take_orders(ctx)
    if orders:
        lines += ["Orders from the Underboss (follow them within your rules):"]
        lines += [f"- {o.get('text', '')}" for o in orders] + [""]
    results = review_finished(ctx)
    if results:
        lines += ["Capo results since your last tick (vetting already ran):"]
        lines += [f"- {text}" for text in results] + [""]
    jobs = [
        j
        for j in jobs_repo.list_for_racket(ctx.conn, r.id)
        if j.status not in ("done", "cancelled")
    ][:MAX_JOBS]
    lines.append("Open jobs:" if jobs else "Open jobs: none.")
    startable: list[str] = []
    for j in jobs:
        crit = " CRITICAL" if j.critical else ""
        why = chains.why_not_start(ctx.conn, j.id)
        chain = f" ({why})" if why else ""
        lines.append(
            f"- #{j.seq} {j.id} [{j.status}] p{j.priority}{crit} attempts {j.attempts}"
            f"{chain}: {j.title}"
        )
        if why is None and j.status in ("backlog", "ready") and not _has_capo(ctx, j.id):
            startable.append(f"#{j.seq}")
        feedback = family.get(ctx.conn, f"pr_feedback:{j.id}")
        if feedback:
            lines.append(f"  PR feedback: {feedback[:400]}")
        note = family.get(ctx.conn, f"don_note:{j.id}")
        if note:  # Don sent a blocked task back with this (D-040)
            lines.append(f"  Don's note when he sent it back: {note[:600]}")
    if startable:
        lines += [
            "",
            f"Ready to start now (nothing unfinished before them): {', '.join(startable)}. "
            "Start every one you can this tick with send_capo: they run side by side on the "
            "Claude crew and queue for the local crew. Don't wait for one to finish.",
        ]
    lines += ["", "Recent Capo hits:"]
    rows = ctx.conn.execute(
        "SELECT id, job_id, crew, status, result FROM hits WHERE racket_id = ? AND role = 'capo' "
        "ORDER BY rowid DESC LIMIT 5",
        (r.id,),
    ).fetchall()
    for h in rows or []:
        result = json.loads(h["result"]) if h["result"] else {}
        summary = (result.get("structured") or {}).get("summary") or ""
        vetting = (result.get("vetting") or {}).get("passed")
        lines.append(
            f"- {h['id']} job {h['job_id']} {h['crew']} {h['status']}"
            f"{'' if vetting is None else ' vetting ' + ('passed' if vetting else 'failed')}"
            f": {summary[:200]}"
        )
    if not rows:
        lines.append("- none yet")
    index = r.dossier_path / "wiki" / "index.md"
    lines += [
        "",
        "Dossier index (wiki/index.md):",
        index.read_text()[:INDEX_CAP] if index.is_file() else "(empty)",
    ]
    return "\n".join(lines)


REVIEW_SINCE = "capo_review_since"  # family: when muster-time review began (D-043)


def review_finished(ctx: TickContext) -> list[str]:
    """Review each Capo hit of this racket that finished since its tick moved on (D-043):
    vetting, escalation and learnings run once, in code; the agent gets the outcome."""
    since = family.get(ctx.conn, REVIEW_SINCE)
    if since is None:  # older hits were reviewed the old way, inside their own tick
        with transaction(ctx.conn):
            family.put(ctx.conn, REVIEW_SINCE, now_iso())
        return []
    p = pending(ctx) or {}
    rows = ctx.conn.execute(
        "SELECT h.id FROM hits h JOIN jobs j ON j.id = h.job_id WHERE h.racket_id = ? "
        "AND h.role = 'capo' AND h.ended_at IS NOT NULL AND h.ended_at >= ? "
        "AND j.status != 'cancelled' ORDER BY h.ended_at",
        (ctx.racket.id, since),
    ).fetchall()
    out: list[str] = []
    for (hit_id,) in rows:
        key = f"capo_reviewed:{hit_id}"
        if hit_id == p.get("hit") or family.get(ctx.conn, key) is not None:
            continue
        with transaction(ctx.conn):
            family.put(ctx.conn, key, now_iso())  # once, even if the review below fails
        result = review_hit(ctx, hit_id)
        job = jobs_repo.get(ctx.conn, str(result["job"]))
        seq = f"#{job.seq}" if job else result["job"]
        vetting = result.get("vetting") or {}
        if vetting.get("passed") and job is not None:
            verdict = _open_review(ctx, job, result)
        else:
            verdict = f"not passed ({(result.get('escalation') or {}).get('next', 'retry')})"
        out.append(
            f"{seq} {result['job']} hit {hit_id} {result['status']}: {verdict}. "
            f"{(result.get('summary') or '')[:200]}"
        )
    # Catch-all: a job left in vetting with a passed vetting (e.g. reviewed before D-048).
    for job in jobs_repo.list_for_racket(ctx.conn, ctx.racket.id, "vetting"):
        if (latest_vetting(ctx, job.id) or {}).get("passed"):
            out.append(f"#{job.seq} {job.id}: {_open_review(ctx, job, {})}")
    return out


def _open_review(ctx: TickContext, job: Job, result: dict[str, object]) -> str:
    """Vetting passed: open the review/PR in code right away (D-048), with the job title and
    the Capo's summary, instead of waiting for the agent to call open_pr."""
    from borgata.consigliere import guards
    from borgata.consigliere.tools import actions

    summary = str(result.get("summary") or "").strip()
    body = (f"{summary}\n\n" if summary else "") + f"Borgata job #{job.seq} (`{job.id}`)."
    try:
        return "vetting passed; " + actions.open_pr(
            ctx, actions.OpenPr(job_id=job.id, title=job.title[:120], body=body[:8000])
        )
    except guards.GuardError as exc:
        if "rebasing it conflicts" not in str(exc):
            return f"vetting passed, but the review didn't open ({exc}); try open_pr"
        # Work merged meanwhile conflicts with this branch: back to a Capo, in code.
        try:
            sent = actions.retry(
                ctx,
                actions.Retry(
                    job_id=job.id, feedback=str(exc), crew=cast(Any, job.crew_used or "local")
                ),
            )
        except guards.GuardError as again:
            return f"behind its base with conflicts, and couldn't be retried: {again}"
        return f"behind its base with conflicts; sent back to a Capo to rebase. {sent}"


def _has_capo(ctx: TickContext, job_id: str) -> bool:
    return (
        ctx.conn.execute(
            "SELECT 1 FROM hits WHERE job_id = ? AND role = 'capo' "
            "AND status IN ('queued', 'running')",
            (job_id,),
        ).fetchone()
        is not None
    )


def take_answers(ctx: TickContext) -> list[dict[str, str]]:
    """Answers to questions asked without waiting (D-038), delivered once. A waiting
    sit-down's answer resumes its tick instead, so it never shows up here."""
    # Any answered question not yet delivered (a waiting tick records its own answer as the
    # same fact when it resumes, so nothing arrives twice).
    rows = ctx.conn.execute(
        "SELECT id, question, answer FROM sitdowns WHERE racket_id = ? AND status = 'answered' "
        "ORDER BY answered_at",
        (ctx.racket.id,),
    ).fetchall()
    waiting = (pending(ctx) or {}).get("sitdown")
    fresh = [
        dict(r)
        for r in rows
        if r["id"] != waiting and ctx.dossier.read_fact(f"sitdown:{r['id']}") is None
    ]
    for a in fresh:
        if is_clean_safe(a["answer"] or ""):
            ctx.dossier.set_fact(f"sitdown:{a['id']}", {"answer": a["answer"]})
        else:  # never quote a secret back; mark it seen all the same
            ctx.dossier.set_fact(f"sitdown:{a['id']}", {"answer": "(withheld: failed Omertà)"})
            a["answer"] = "(withheld: it looked like a secret)"
    return fresh


def take_dismissed(ctx: TickContext) -> list[str]:
    """Questions Don waved away (D-039), told once. Deleted tasks' questions aren't."""
    rows = ctx.conn.execute(
        "SELECT s.id, s.question FROM sitdowns s LEFT JOIN jobs j ON j.id = s.job_id "
        "WHERE s.racket_id = ? AND s.status = 'cancelled' AND s.thread_id = ? "
        "AND (j.id IS NULL OR j.status != 'cancelled') ORDER BY s.answered_at",
        (ctx.racket.id, NO_WAIT_THREAD),
    ).fetchall()
    fresh = [r for r in rows if ctx.dossier.read_fact(f"sitdown:{r['id']}") is None]
    for r in fresh:
        ctx.dossier.set_fact(f"sitdown:{r['id']}", {"dismissed": True})
    return [r["question"] for r in fresh]


def take_orders(ctx: TickContext) -> list[dict[str, str]]:
    """Orders the Underboss agent left for this racket (family `orders:<id>`); read once."""
    key = f"orders:{ctx.racket.id}"
    orders = family.get_json(ctx.conn, key) or []
    if orders:
        with transaction(ctx.conn):
            family.delete(ctx.conn, key)
    return list(orders)
