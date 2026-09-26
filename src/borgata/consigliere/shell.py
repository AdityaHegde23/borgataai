"""The Consigliere's guarded shell (§8.2): muster → agent ⇄ tools → wrap_up.

LangGraph only runs the loop: checkpoints (thread = racket id), the two interrupts, and the
budget. Everything that must hold whatever the model says lives in the tools and guards.

- The tools node runs ONE tool call per step, so when a tool interrupts (send_capo,
  call_sitdown) and LangGraph re-runs that node on resume, nothing else runs twice.
- Two invalid model turns in a row (unknown tool, bad arguments, no tool call) — or the
  model being unreachable — switch the tick to the deterministic fallback (§8.2.4).
- Budgets (tool calls, tokens, wall clock) end the tick in wrap_up.
"""

from __future__ import annotations

import json
from typing import Any, Literal, TypedDict

import structlog
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from borgata.consigliere import fallback, muster
from borgata.consigliere.agent import system_prompt
from borgata.consigliere.context import TickContext
from borgata.consigliere.guards import GuardError
from borgata.consigliere.tools import BY_NAME
from borgata.db import kickups, ledger
from borgata.db.tx import transaction
from borgata.dossier import DossierError

log = structlog.get_logger(__name__)

MAX_INVALID = 2
_ARG_CAP = 300
_CONTENT_ARGS = {"contract", "content", "body", "feedback", "question", "context", "value"}


class TickState(TypedDict, total=False):
    messages: list[BaseMessage]
    pending_calls: list[dict[str, Any]]
    ended: bool
    end_summary: str
    mode: Literal["agent", "fallback"]
    invalid: int


def build_graph(
    ctx: TickContext, model: Runnable[Any, Any] | None, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    def muster_node(state: TickState) -> TickState:
        return {
            "messages": [SystemMessage(system_prompt(ctx)), HumanMessage(muster.brief(ctx))],
            "pending_calls": [],
            "ended": False,
            "end_summary": "",
            "mode": "fallback" if ctx.fallback or model is None else "agent",
            "invalid": 0,
        }

    def agent_node(state: TickState) -> TickState:
        if (reason := ctx.budget.exhausted()) is not None:
            return {"ended": True, "end_summary": f"stopped: {reason}"}
        messages = list(state.get("messages") or [])
        assert model is not None
        try:
            reply = model.invoke(messages)
        except Exception as exc:  # model down, timeout, bad response
            _ledger(ctx, "consigliere_model_error", {"error": str(exc)[:300]})
            return {"mode": "fallback"}
        usage = getattr(reply, "usage_metadata", None) or {}
        ctx.budget.used_tokens += int(usage.get("total_tokens") or 0)
        calls, problems = _validate(reply)
        messages.append(reply)
        if problems:
            messages += problems
            invalid = state.get("invalid", 0) + 1
            if invalid >= MAX_INVALID:
                _ledger(ctx, "consigliere_invalid_calls", {"count": invalid})
                return {
                    "messages": messages,
                    "invalid": invalid,
                    "mode": "fallback",
                    "pending_calls": [],
                }
            return {"messages": messages, "invalid": invalid, "pending_calls": []}
        return {"messages": messages, "invalid": 0, "pending_calls": calls}

    def tools_node(state: TickState) -> TickState:
        calls = list(state.get("pending_calls") or [])
        call = calls.pop(0)
        ctx.current_call_id = call["id"]
        tool = BY_NAME[call["name"]]
        status = "ok"
        try:
            text = tool.fn(ctx, tool.args.model_validate(call["args"]))
        except GraphInterrupt:
            raise
        except (GuardError, DossierError, ValidationError) as exc:
            status, text = "refused", f"refused: {exc}"
        except Exception as exc:  # a tool bug must not kill the tick
            log.exception("tool_failed", tool=tool.name)
            status, text = "error", f"error: {exc}"
        ctx.budget.used_steps += 1
        _ledger(ctx, f"tool:{tool.name}", {"args": _redact(call["args"]), "status": status})
        messages = [*(state.get("messages") or []), ToolMessage(text, tool_call_id=call["id"])]
        out: TickState = {"messages": messages, "pending_calls": calls}
        if tool.name == "end_tick":
            out |= {"ended": True, "end_summary": str(call["args"].get("summary", ""))[:500]}
        return out

    def fallback_node(state: TickState) -> TickState:
        summary = fallback.run(ctx)
        return {"ended": True, "end_summary": f"fallback: {summary}"}

    def wrap_up(state: TickState) -> TickState:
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
        return {}

    def after_agent(state: TickState) -> str:
        if state.get("mode") == "fallback":
            return "fallback"
        if state.get("ended"):
            return "wrap_up"
        return "tools" if state.get("pending_calls") else "agent"

    def after_tools(state: TickState) -> str:
        if state.get("ended") or ctx.budget.exhausted():
            return "wrap_up"
        return "tools" if state.get("pending_calls") else "agent"

    g: StateGraph[TickState] = StateGraph(TickState)
    g.add_node("muster", muster_node)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_node("fallback", fallback_node)
    g.add_node("wrap_up", wrap_up)
    g.add_edge(START, "muster")
    g.add_conditional_edges(
        "muster", lambda s: "fallback" if s.get("mode") == "fallback" else "agent"
    )
    g.add_conditional_edges("agent", after_agent)
    g.add_conditional_edges("tools", after_tools)
    g.add_edge("fallback", "wrap_up")
    g.add_edge("wrap_up", END)
    return g.compile(checkpointer=checkpointer)


def _validate(reply: Any) -> tuple[list[dict[str, Any]], list[BaseMessage]]:
    """Known tool names with arguments that parse; otherwise error messages for the model."""
    if not isinstance(reply, AIMessage):
        return [], [HumanMessage("Reply with tool calls only.")]
    problems: list[BaseMessage] = []
    for bad in reply.invalid_tool_calls:
        problems.append(
            ToolMessage(
                f"invalid tool call: {bad.get('error')}", tool_call_id=bad.get("id") or "invalid"
            )
        )
    calls: list[dict[str, Any]] = []
    for call in reply.tool_calls:
        tool = BY_NAME.get(call["name"])
        call_id = call.get("id") or f"call-{len(calls)}"
        if tool is None:
            problems.append(ToolMessage(f"unknown tool {call['name']!r}", tool_call_id=call_id))
            continue
        try:
            tool.args.model_validate(call["args"])
        except ValidationError as exc:
            problems.append(
                ToolMessage(
                    f"bad arguments for {tool.name}: {exc.errors()[:3]}", tool_call_id=call_id
                )
            )
            continue
        calls.append({"id": call_id, "name": call["name"], "args": call["args"]})
    if not calls and not problems:
        problems.append(HumanMessage("Call one of your tools, or end_tick if you are done."))
    return (calls if not problems else []), problems


def _redact(args: dict[str, Any]) -> dict[str, Any]:
    """Ledger copy of tool arguments: long or free-text values are summarised, not stored."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        if key in _CONTENT_ARGS or len(text) > _ARG_CAP:
            out[key] = f"<{len(text)} chars>"
        else:
            out[key] = value
    return out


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
