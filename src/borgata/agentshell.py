"""The guarded agent shell shared by the Consigliere (§8.2) and the Underboss agent (§8.9).

muster → agent ⇄ tools → wrap_up, on LangGraph with a checkpointer. LangGraph only runs
the loop; the agent-specific parts come in through a `ShellSpec`:

- The tools node runs ONE tool call per step, so when a tool interrupts and LangGraph
  re-runs that node on resume, nothing else runs twice.
- Two invalid model turns in a row (unknown tool, bad arguments, no tool call) — or the
  model being unreachable — switch the tick to the spec's deterministic fallback.
- Budgets (tool calls, tokens, wall clock) end the tick in wrap_up.
- Every tool call is ledgered with free-text arguments reduced to their length.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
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
from pydantic import BaseModel, ValidationError

from borgata import observe

log = structlog.get_logger(__name__)

MAX_INVALID = 2
_ARG_CAP = 300
_CONTENT_ARGS = {"contract", "content", "body", "feedback", "question", "context", "value", "text"}


class Refusal(Exception):
    """A guard said no; the message goes back to the model as the tool result."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    fn: Callable[[Any, Any], str]  # (bound context, parsed args) -> result text

    def schema(self) -> dict[str, Any]:
        """OpenAI-style function schema for bind_tools."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args.model_json_schema(),
            },
        }


@dataclass
class Budget:
    steps: int
    tokens: int
    seconds: float
    used_steps: int = 0
    used_tokens: int = 0
    started: float = field(default_factory=time.monotonic)

    def exhausted(self) -> str | None:
        if self.used_steps >= self.steps:
            return f"step budget ({self.steps}) used up"
        if self.used_tokens >= self.tokens:
            return f"token budget ({self.tokens}) used up"
        if time.monotonic() - self.started >= self.seconds:
            return f"time budget ({self.seconds:.0f}s) used up"
        return None


class TickState(TypedDict, total=False):
    messages: list[BaseMessage]
    pending_calls: list[dict[str, Any]]
    ended: bool
    end_summary: str
    mode: Literal["agent", "fallback"]
    invalid: int


@dataclass
class ShellSpec:
    ctx: Any  # handed to every tool function
    tools: dict[str, Tool]
    budget: Budget
    system_prompt: Callable[[], str]
    brief: Callable[[], str]
    fallback: Callable[[], str]
    wrap_up: Callable[[TickState], None]
    ledger: Callable[[str, dict[str, Any]], None]
    set_call_id: Callable[[str], None]
    refusals: tuple[type[Exception], ...] = (Refusal,)
    start_in_fallback: bool = False
    # Called after every tool call; non-empty text (e.g. Capo results that arrived meanwhile)
    # is appended to that tool's result, so a long tick sees news as it happens.
    news: Callable[[], str] | None = None
    # A successful call to one of these ends the tick, like end_tick, with no extra model step.
    final_tools: frozenset[str] = frozenset()


def build_graph(
    spec: ShellSpec, model: Runnable[Any, Any] | None, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    refusals = (*spec.refusals, ValidationError)

    def muster_node(state: TickState) -> TickState:
        return {
            "messages": [SystemMessage(spec.system_prompt()), HumanMessage(spec.brief())],
            "pending_calls": [],
            "ended": False,
            "end_summary": "",
            "mode": "fallback" if spec.start_in_fallback or model is None else "agent",
            "invalid": 0,
        }

    def agent_node(state: TickState) -> TickState:
        if (reason := spec.budget.exhausted()) is not None:
            return {"ended": True, "end_summary": f"stopped: {reason}"}
        messages = list(state.get("messages") or [])
        assert model is not None
        started = time.perf_counter()
        try:
            reply = model.invoke(messages)
        except Exception as exc:  # model down, timeout, bad response
            observe.record(
                "chat",
                (time.perf_counter() - started) * 1000,
                **{"gen_ai.operation.name": "chat", "error.type": type(exc).__name__},
            )
            spec.ledger("agent_model_error", {"error": str(exc)[:300]})
            return {"mode": "fallback"}
        usage = getattr(reply, "usage_metadata", None) or {}
        spec.budget.used_tokens += int(usage.get("total_tokens") or 0)
        observe.record(
            "chat",
            (time.perf_counter() - started) * 1000,
            **{
                "gen_ai.operation.name": "chat",
                "gen_ai.usage.input_tokens": usage.get("input_tokens"),
                "gen_ai.usage.output_tokens": usage.get("output_tokens"),
            },
        )
        calls, problems = _validate(reply, spec.tools)
        messages.append(reply)
        if problems:
            messages += problems
            invalid = state.get("invalid", 0) + 1
            if invalid >= MAX_INVALID:
                spec.ledger("agent_invalid_calls", {"count": invalid})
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
        spec.set_call_id(call["id"])
        tool = spec.tools[call["name"]]
        status = "ok"
        started = time.perf_counter()
        try:
            text = tool.fn(spec.ctx, tool.args.model_validate(call["args"]))
        except GraphInterrupt:
            raise
        except refusals as exc:
            status, text = "refused", f"refused: {exc}"
        except Exception as exc:  # a tool bug must not kill the tick
            log.exception("tool_failed", tool=tool.name)
            status, text = "error", f"error: {exc}"
        observe.record(
            "execute_tool",
            (time.perf_counter() - started) * 1000,
            **{
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": tool.name,
                "borgata.tool.status": status,
            },
        )
        spec.budget.used_steps += 1
        spec.ledger(f"tool:{tool.name}", {"args": redact(call["args"]), "status": status})
        if spec.news is not None and tool.name != "end_tick":
            try:
                if extra := spec.news():
                    text = f"{text}\n\n--- Meanwhile ---\n{extra}"
            except Exception:  # news must never break the tick
                log.exception("agent_news_failed")
        messages = [*(state.get("messages") or []), ToolMessage(text, tool_call_id=call["id"])]
        out: TickState = {"messages": messages, "pending_calls": calls}
        if tool.name == "end_tick":
            out |= {"ended": True, "end_summary": str(call["args"].get("summary", ""))[:500]}
        elif tool.name in spec.final_tools and status == "ok":
            out |= {"ended": True, "end_summary": f"{tool.name}: {text}"[:500]}
        return out

    def fallback_node(state: TickState) -> TickState:
        return {"ended": True, "end_summary": f"fallback: {spec.fallback()}"}

    def wrap_up_node(state: TickState) -> TickState:
        spec.wrap_up(state)
        return {}

    def after_agent(state: TickState) -> str:
        if state.get("mode") == "fallback":
            return "fallback"
        if state.get("ended"):
            return "wrap_up"
        return "tools" if state.get("pending_calls") else "agent"

    def after_tools(state: TickState) -> str:
        if state.get("ended") or spec.budget.exhausted():
            return "wrap_up"
        return "tools" if state.get("pending_calls") else "agent"

    g: StateGraph[TickState] = StateGraph(TickState)
    g.add_node("muster", muster_node)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_node("fallback", fallback_node)
    g.add_node("wrap_up", wrap_up_node)
    g.add_edge(START, "muster")
    g.add_conditional_edges(
        "muster", lambda s: "fallback" if s.get("mode") == "fallback" else "agent"
    )
    g.add_conditional_edges("agent", after_agent)
    g.add_conditional_edges("tools", after_tools)
    g.add_edge("fallback", "wrap_up")
    g.add_edge("wrap_up", END)
    return g.compile(checkpointer=checkpointer)


def _validate(reply: Any, tools: dict[str, Tool]) -> tuple[list[dict[str, Any]], list[BaseMessage]]:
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
        tool = tools.get(call["name"])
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


def redact(args: dict[str, Any]) -> dict[str, Any]:
    """Ledger copy of tool arguments: long or free-text values are summarised, not stored."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        out[key] = f"<{len(text)} chars>" if key in _CONTENT_ARGS or len(text) > _ARG_CAP else value
    return out
