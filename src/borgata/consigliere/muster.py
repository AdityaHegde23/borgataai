"""Muster: the compact situation brief that opens every tick (§8.2). Deterministic.

Context, dossier and code come in through tools; the brief only says where things stand:
jobs, recent hits, Underboss orders, PR feedback and the dossier's index.
"""

from __future__ import annotations

import json

from borgata.consigliere import oldjobs
from borgata.consigliere.context import TickContext
from borgata.db import family
from borgata.db import jobs as jobs_repo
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


def take_orders(ctx: TickContext) -> list[dict[str, str]]:
    """Orders the Underboss agent left for this racket (family `orders:<id>`); read once."""
    key = f"orders:{ctx.racket.id}"
    orders = family.get_json(ctx.conn, key) or []
    if orders:
        with transaction(ctx.conn):
            family.delete(ctx.conn, key)
    return list(orders)
