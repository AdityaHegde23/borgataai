"""The Audience turn's brief. One question, two tool groups, then stop.

This does not publish the Morning Word and it does not move `underboss_last_tick`,
so a conversation doesn't consume the scheduled family tick.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver

from borgata import place
from borgata.agentshell import Refusal, ShellSpec, TickState
from borgata.agentshell import build_graph as build_shell
from borgata.audience import memory
from borgata.audience.turn.tools import audience_tools
from borgata.clock import now_iso
from borgata.db import ledger
from borgata.db.tx import transaction
from borgata.dossier import DossierError
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.morning_word import template
from borgata.underboss.agent.shell import system_prompt

SPOKEN_FALLBACK = "I can't think right now. The family status is on the Books."


def build_graph(
    ctx: UnderbossContext, model: Runnable[Any, Any] | None, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    return build_shell(make_spec(ctx), model, checkpointer)


def make_spec(ctx: UnderbossContext) -> ShellSpec:
    def set_call_id(call_id: str) -> None:
        ctx.current_call_id = call_id

    return ShellSpec(
        ctx=ctx,
        tools=audience_tools(),
        budget=ctx.budget,
        system_prompt=lambda: _prompt(ctx),
        brief=lambda: brief(ctx),
        fallback=lambda: fallback(ctx),
        wrap_up=lambda state: _wrap_up(ctx, state),
        ledger=lambda action, detail: _ledger(ctx, action.replace("agent_", "audience_"), detail),
        set_call_id=set_call_id,
        refusals=(Refusal, DossierError),
        start_in_fallback=ctx.fallback,
        final_tools=frozenset({"answer_audience"}),
    )


JIMMY_PROMPTS = Path("config") / "jimmy" / "prompts"


def _prompt(ctx: UnderbossContext) -> str:
    extra = ctx.settings.home / JIMMY_PROMPTS / "audience.md"
    base = system_prompt(ctx)
    if extra.is_file():
        return base + "\n\n" + extra.read_text()
    return base


def brief(ctx: UnderbossContext) -> str:
    row = _open(ctx)
    lines = [
        f"Now: {now_iso()}. You are Jimmy. Don is waiting.",
        "",
    ]
    here = place.where(ctx.settings.data_dir)
    if here is not None:
        lines += [place.line(here), ""]
    if row is None:
        lines.append("No open Audience question. Call end_tick.")
        return "\n".join(lines)
    lines += [
        f"Question {row['id']}: {row['question']}",
        "",
        "What you know about Don (the nightly digest wrote this):",
        _known(ctx) or "(nothing yet)",
        "",
        "Today so far:",
        memory.session(ctx.conn, skip_id=str(row["id"])) or "(nothing yet today)",
        "",
        "Recent exchange in full (use this when he says again, or that song):",
        _recent(ctx, str(row["id"])),
        "",
        "Older days are in the memory book: call recall when the question needs them.",
        "",
        "Family dossier index (only if the question is about the rackets):",
        _index(ctx, notebook=False),
    ]
    return "\n".join(lines)


def fallback(ctx: UnderbossContext) -> str:
    """Model down: a short spoken line, and the family status on the Books."""
    row = _open(ctx)
    if row is None:
        return "nothing to say without a model"
    status = template(ctx.conn, datetime.now(UTC))
    with transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE questions SET answer = ?, spoken = ?, status = 'answered', "
            "answered_by = 'template', answered_at = ? WHERE id = ?",
            (
                "Jimmy's model is unavailable right now. Here is where the family stands:\n\n"
                + status,
                SPOKEN_FALLBACK,
                now_iso(),
                row["id"],
            ),
        )
        ledger.write(ctx.conn, ctx.actor, "audience_answered_by_template", detail={"id": row["id"]})
    return "answered from the template"


def _known(ctx: UnderbossContext) -> str:
    def read(page: str) -> str | None:
        try:
            return ctx.notebook.read_page(page).text
        except DossierError:
            return None

    return memory.known(read)


def _recent(ctx: UnderbossContext, skip_id: str) -> str:
    """The last few things Don asked and Jimmy answered. Not the open question."""
    rows = ctx.conn.execute(
        "SELECT question, answer FROM questions WHERE channel = 'audience' AND status = 'answered' "
        "AND id != ? ORDER BY answered_at DESC LIMIT 6",
        (skip_id,),
    ).fetchall()
    if not rows:
        return "(none yet)"
    lines = []
    for row in reversed(rows):
        answer = " ".join((row["answer"] or "").split())
        if len(answer) > 1500:
            answer = answer[:1499].rsplit(" ", 1)[0] + "."
        lines.append(f"Don: {row['question']}\nJimmy: {answer}")
    return "\n\n".join(lines)


def _open(ctx: UnderbossContext) -> sqlite3.Row | None:
    return ctx.conn.execute(
        "SELECT id, question FROM questions WHERE status = 'open' AND channel = 'audience' "
        "ORDER BY created_at LIMIT 1"
    ).fetchone()


def _index(ctx: UnderbossContext, *, notebook: bool) -> str:
    store = ctx.notebook if notebook else ctx.dossier
    try:
        return store.read_page("index").text[:1500]
    except DossierError:
        return "(empty)"


def _wrap_up(ctx: UnderbossContext, state: TickState) -> None:
    """If the model searched and never answered, say so. Otherwise the engine starts over."""
    row = _open(ctx)
    summary = (state.get("end_summary") or "")[:300]
    with transaction(ctx.conn):
        if row is not None:
            spoken = "I don't have a clean answer yet."
            ctx.conn.execute(
                "UPDATE questions SET answer = ?, spoken = ?, status = 'answered', "
                "answered_by = ?, answered_at = ? WHERE id = ?",
                (
                    spoken + " The turn ran out of steps.",
                    spoken,
                    ctx.actor,
                    now_iso(),
                    row["id"],
                ),
            )
            ledger.write(ctx.conn, ctx.actor, "question_answered", detail={"id": row["id"]})
        ledger.write(
            ctx.conn,
            ctx.actor,
            "audience_turn_end",
            detail={
                "summary": summary,
                "steps": ctx.budget.used_steps,
                "mode": state.get("mode", "agent"),
            },
        )


def _ledger(ctx: UnderbossContext, action: str, detail: dict[str, Any]) -> None:
    with transaction(ctx.conn):
        ledger.write(ctx.conn, ctx.actor, action, detail=detail)
