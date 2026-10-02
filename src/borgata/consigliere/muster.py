"""Muster: the compact situation brief that opens every tick (§8.2). Deterministic.

Context, dossier and code come in through tools; the brief only says where things stand:
jobs, recent hits, Underboss orders, PR feedback and the dossier's index.
"""

from __future__ import annotations

import json

from borgata.consigliere import oldjobs
from borgata.consigliere.context import TickContext
from borgata.consigliere.guards import is_clean_safe
from borgata.db import family
from borgata.db import jobs as jobs_repo
from borgata.db.sitdowns import NO_WAIT_THREAD
from borgata.db.tx import transaction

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
    jobs = [
        j
        for j in jobs_repo.list_for_racket(ctx.conn, r.id)
        if j.status not in ("done", "cancelled")
    ][:MAX_JOBS]
    lines.append("Open jobs:" if jobs else "Open jobs: none.")
    for j in jobs:
        crit = " CRITICAL" if j.critical else ""
        lines.append(f"- {j.id} [{j.status}] p{j.priority}{crit} attempts {j.attempts}: {j.title}")
        feedback = family.get(ctx.conn, f"pr_feedback:{j.id}")
        if feedback:
            lines.append(f"  PR feedback: {feedback[:400]}")
        note = family.get(ctx.conn, f"don_note:{j.id}")
        if note:  # Don sent a blocked task back with this (D-040)
            lines.append(f"  Don's note when he sent it back: {note[:600]}")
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


def take_answers(ctx: TickContext) -> list[dict[str, str]]:
    """Answers to questions asked without waiting (D-038), delivered once. A waiting
    sit-down's answer resumes its tick instead, so it never shows up here."""
    rows = ctx.conn.execute(
        "SELECT id, question, answer FROM sitdowns WHERE racket_id = ? AND status = 'answered' "
        "AND thread_id = ? ORDER BY answered_at",
        (ctx.racket.id, NO_WAIT_THREAD),
    ).fetchall()
    fresh = [dict(r) for r in rows if ctx.dossier.read_fact(f"sitdown:{r['id']}") is None]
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
