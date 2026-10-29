"""The Underboss agent's tick (§8.9): the shared guarded shell with the family toolset.

muster → agent ⇄ tools → wrap_up. The brief shows what's waiting: P1s to word, the
Morning Word if due, alarming kick-ups, Don's answers to family sit-downs. The deterministic
fallback (model down or garbage) publishes the templated Morning Word when it is due and
nothing else: no orders, no pauses (§8.9). P1 texts fall back to their templates in the
engine anyway.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver

from borgata.agentshell import Refusal, ShellSpec, TickState
from borgata.agentshell import build_graph as build_shell
from borgata.clock import now_iso
from borgata.db import family, ledger
from borgata.db.tx import transaction
from borgata.dossier import DossierError
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.morning_word import MORNING_KEY, template, written_today
from borgata.underboss.agent.tools import BY_NAME

PROMPTS = Path("config") / "underboss"
LAST_TICK = "underboss_last_tick"
ALARMING = ("blocked", "risk", "sitdown_required")


def build_graph(
    ctx: UnderbossContext, model: Runnable[Any, Any] | None, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    return build_shell(make_spec(ctx), model, checkpointer)


def make_spec(ctx: UnderbossContext) -> ShellSpec:
    """Everything a tick is made of, whichever loop drives it (LangGraph, or Claude Code
    through `borgata.agent_mcp`, D-049)."""

    def set_call_id(call_id: str) -> None:
        ctx.current_call_id = call_id

    spec = ShellSpec(
        ctx=ctx,
        tools=BY_NAME,
        budget=ctx.budget,
        system_prompt=lambda: system_prompt(ctx),
        brief=lambda: brief(ctx),
        fallback=lambda: fallback(ctx),
        wrap_up=lambda state: _wrap_up(ctx, state),
        ledger=lambda action, detail: _ledger(ctx, action.replace("agent_", "underboss_"), detail),
        set_call_id=set_call_id,
        refusals=(Refusal, DossierError),
        start_in_fallback=ctx.fallback,
    )
    return spec


def system_prompt(ctx: UnderbossContext) -> str:
    home = ctx.settings.home
    parts = [(home / PROMPTS / "prompts" / "system.md").read_text()]
    for name in ("rules.md", "priorities.md", "don.md"):
        path = home / PROMPTS / name
        if path.is_file():
            parts.append(path.read_text())
    return "\n\n".join(parts)


def brief(ctx: UnderbossContext) -> str:
    ctx.dossier.sync()
    now = datetime.now(UTC)
    last = family.get(ctx.conn, LAST_TICK) or (now - timedelta(hours=24)).isoformat()
    lines = [f"Now: {now_iso()}. Last tick: {last}.", ""]
    pending = ctx.conn.execute(
        "SELECT key, value FROM family WHERE key LIKE 'p1_pending:%'"
    ).fetchall()
    if pending:
        lines.append(
            "P1s waiting for your words (word_p1 each, now; the template goes out if you don't):"
        )
        for row in pending:
            alert = json.loads(row["value"])
            lines.append(f"- {row['key'].removeprefix('p1_pending:')}: {alert.get('text')}")
        lines.append("")
    questions = ctx.conn.execute(
        "SELECT id, question FROM questions WHERE status = 'open' AND channel = 'books' "
        "ORDER BY created_at"
    ).fetchall()
    if questions:
        lines.append(
            "Don asked (answer each with answer_don; use roll_call and read_kickups; "
            "say plainly what you don't know):"
        )
        lines += [f"- {q['id']}: {q['question']}" for q in questions]
        lines.append("")
    if morning_due(ctx, now):
        lines += ["The Morning Word is due. Starting point:", template(ctx.conn, now), ""]
    kicks = ctx.conn.execute(
        "SELECT racket_id, kind, urgency, summary FROM kickups WHERE created_at > ? "
        "AND racket_id NOT IN (SELECT id FROM rackets WHERE status = 'paused') "
        "ORDER BY created_at DESC LIMIT 40",
        (last,),
    ).fetchall()
    lines.append("Kick-ups since your last tick:" if kicks else "No new kick-ups.")
    for k in kicks:
        flag = " !" if k["kind"] in ALARMING or k["urgency"] == "high" else ""
        lines.append(f"-{flag} {k['racket_id']} [{k['kind']}/{k['urgency']}] {k['summary']}")
    answered = ctx.conn.execute(
        "SELECT id, question, answer FROM family_sitdowns WHERE status = 'answered' "
        "AND answered_at > ?",
        (last,),
    ).fetchall()
    for a in answered:
        lines.append(
            f"Don answered family sit-down {a['id']} ({a['question'][:120]}): {a['answer']}"
        )
    index = ctx.dossier.read_page("index").text[:2000] if _has_index(ctx) else "(empty)"
    lines += ["", "Your dossier index:", index]
    return "\n".join(lines)


def _has_index(ctx: UnderbossContext) -> bool:
    try:
        ctx.dossier.read_page("index")
    except DossierError:
        return False
    return True


def morning_due(ctx: UnderbossContext, now: datetime) -> bool:
    local = now.astimezone()
    return local.hour >= ctx.settings.engine.morning_hour and not written_today(
        ctx.conn, now.date().isoformat()
    )


def fallback(ctx: UnderbossContext) -> str:
    """Model down or garbage: templated Morning Word if due, and Don's open questions get
    the family status from the same template; no orders (§8.9)."""
    now = datetime.now(UTC)
    answered = _answer_questions_from_template(ctx, now)
    if not morning_due(ctx, now):
        return (
            f"answered {answered} questions from templates"
            if answered
            else ("nothing to do without a model")
        )
    with transaction(ctx.conn):
        family.put_json(
            ctx.conn,
            MORNING_KEY,
            {"text": template(ctx.conn, now), "at": now_iso(), "by": "template"},
        )
        ledger.write(ctx.conn, ctx.actor, "morning_word_written", detail={"by": "template"})
    return "templated Morning Word published"


def _answer_questions_from_template(ctx: UnderbossContext, now: datetime) -> int:
    rows = ctx.conn.execute(
        "SELECT id FROM questions WHERE status = 'open' AND channel = 'books'"
    ).fetchall()
    if not rows:
        return 0
    status = template(ctx.conn, now)
    with transaction(ctx.conn):
        for row in rows:
            ctx.conn.execute(
                "UPDATE questions SET answer = ?, status = 'answered', answered_by = 'template', "
                "answered_at = ? WHERE id = ?",
                (
                    "The Underboss's model is unavailable right now. Here is where the family "
                    f"stands:\n\n{status}",
                    now_iso(),
                    row["id"],
                ),
            )
        ledger.write(
            ctx.conn, ctx.actor, "questions_answered_by_template", detail={"count": len(rows)}
        )
    return len(rows)


def _wrap_up(ctx: UnderbossContext, state: TickState) -> None:
    with transaction(ctx.conn):
        family.put(ctx.conn, LAST_TICK, now_iso())
        ledger.write(
            ctx.conn,
            ctx.actor,
            "underboss_tick_end",
            detail={
                "summary": (state.get("end_summary") or "")[:300],
                "steps": ctx.budget.used_steps,
                "mode": state.get("mode", "agent"),
            },
        )


def _ledger(ctx: UnderbossContext, action: str, detail: dict[str, Any]) -> None:
    with transaction(ctx.conn):
        ledger.write(ctx.conn, ctx.actor, action, detail=detail)
