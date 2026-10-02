"""The Consigliere's guarded shell (§8.2): muster → agent ⇄ tools → wrap_up.

A thin adapter over `borgata.agentshell` (shared with the Underboss agent).

LangGraph only runs the loop: checkpoints (thread = racket id), the two interrupts, and the
budget. Everything that must hold whatever the model says lives in the tools and guards.

- The tools node runs ONE tool call per step, so when a tool interrupts (send_capo,
  call_sitdown) and LangGraph re-runs that node on resume, nothing else runs twice.
- Two invalid model turns in a row (unknown tool, bad arguments, no tool call) — or the
  model being unreachable — switch the tick to the deterministic fallback (§8.2.4).
- Budgets (tool calls, tokens, wall clock) end the tick in wrap_up.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver

from borgata.agentshell import ShellSpec, TickState
from borgata.agentshell import build_graph as build_shell
from borgata.consigliere import fallback, muster
from borgata.consigliere.agent import system_prompt
from borgata.consigliere.context import TickContext
from borgata.consigliere.guards import GuardError
from borgata.consigliere.tools import BY_NAME
from borgata.db import kickups, ledger
from borgata.db.tx import transaction
from borgata.dossier import DossierError

__all__ = ["TickState", "build_graph", "make_spec"]


def build_graph(
    ctx: TickContext, model: Runnable[Any, Any] | None, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    return build_shell(make_spec(ctx), model, checkpointer)


def make_spec(ctx: TickContext) -> ShellSpec:
    """Everything a tick is made of, whichever loop drives it (LangGraph, or Claude Code
    through `borgata.agent_mcp`, D-049)."""

    def set_call_id(call_id: str) -> None:
        ctx.current_call_id = call_id

    spec = ShellSpec(
        ctx=ctx,
        tools=BY_NAME,
        budget=ctx.budget,
        system_prompt=lambda: system_prompt(ctx),
        brief=lambda: muster.brief(ctx),
        fallback=lambda: fallback.run(ctx),
        wrap_up=lambda state: _wrap_up(ctx, state),
        ledger=lambda action, detail: _ledger(
            ctx, action.replace("agent_", "consigliere_"), detail
        ),
        set_call_id=set_call_id,
        refusals=(GuardError, DossierError),
        start_in_fallback=ctx.fallback,
        news=lambda: _capo_news(ctx),
    )
    return spec


def _capo_news(ctx: TickContext) -> str:
    """Capo hits that finished during this tick, reviewed now (vetting ran): D-044."""
    results = muster.review_finished(ctx)
    return "Capo results:\n" + "\n".join(f"- {r}" for r in results) if results else ""


def _wrap_up(ctx: TickContext, state: TickState) -> None:
    """Deterministic: every tick leaves a kick-up; a fallback tick also kicks up a risk."""
    summary = state.get("end_summary") or "tick ended"
    with transaction(ctx.conn):
        if not _kicked_up_this_tick(ctx):
            kickups.add(ctx.conn, ctx.racket.id, "progress", summary[:500])
        if state.get("mode") == "fallback":
            kickups.add(
                ctx.conn,
                ctx.racket.id,
                "risk",
                "The Consigliere ran its deterministic fallback this tick.",
            )
        ledger.write(
            ctx.conn,
            ctx.actor,
            "consigliere_tick_end",
            racket_id=ctx.racket.id,
            detail={
                "summary": summary[:300],
                "steps": ctx.budget.used_steps,
                "mode": state.get("mode", "agent"),
            },
        )


def _kicked_up_this_tick(ctx: TickContext) -> bool:
    row = ctx.conn.execute(
        "SELECT COUNT(*) FROM kickups WHERE racket_id = ? AND created_at >= ("
        "SELECT started_at FROM hits WHERE id = ?)",
        (ctx.racket.id, ctx.hit_id),
    ).fetchone()
    return bool(row and row[0])


def _ledger(ctx: TickContext, action: str, detail: dict[str, Any]) -> None:
    with transaction(ctx.conn):
        ledger.write(ctx.conn, ctx.actor, action, racket_id=ctx.racket.id, detail=detail)
