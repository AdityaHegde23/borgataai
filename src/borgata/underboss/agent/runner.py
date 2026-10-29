"""One Underboss agent tick in its own process: `python -m borgata.underboss.agent.runner`.

The engine spawns it by module name and never imports it (no LLM libraries in the engine).
Checkpoints: `data/checkpoints.db`, thread `underboss` (§8.9).
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from typing import Any

import structlog
from langgraph.checkpoint.sqlite import SqliteSaver

from borgata import agent_route, agentcode, keys, log, observe
from borgata.agentshell import Budget
from borgata.config import Settings, load_settings
from borgata.db import hits as hits_repo
from borgata.db import ledger
from borgata.db.connection import connect
from borgata.db.tx import transaction
from borgata.plugins.registry import Registry, get_registry
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.shell import build_graph, make_spec

logger = structlog.get_logger(__name__)
STEPS = 20
TOKENS = 200_000
SECONDS = 10 * 60


def make_model(
    ctx: UnderbossContext, route: agent_route.Route | None = None, *, think: bool | None = None
) -> Any:
    """`think` overrides `underboss_think` for this one model (the Jimmy tab sets it)."""
    route = route or agent_route.for_underboss(ctx.conn, ctx.settings)
    if route.kind == "api" and route.key_account:
        key = keys.get(route.key_account)
        if key:
            from langchain_anthropic import ChatAnthropic

            return ChatAnthropic(  # type: ignore[call-arg]
                model_name=ctx.settings.crews.claude.api_model,
                api_key=key,  # type: ignore[arg-type]
                max_tokens_to_sample=2048,
                timeout=120,
                stop=None,
            )
    from langchain_ollama import ChatOllama

    local = ctx.settings.crews.local
    return ChatOllama(
        model=local.model,
        base_url=local.ollama_url,
        temperature=0.2,
        num_ctx=local.num_ctx,
        reasoning=bool(local.underboss_think if think is None else think),
        keep_alive="10m",
        client_kwargs={"timeout": 300},
    )


def underboss_context(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    fallback: bool = False,
) -> UnderbossContext:
    return UnderbossContext(
        conn, settings, registry, hit_id, Budget(STEPS, TOKENS, SECONDS), fallback=fallback
    )


def run_tick(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    model: Any = None,
    fallback: bool = False,
) -> str:
    ctx = underboss_context(conn, settings, registry, hit_id, fallback=fallback)
    route = agent_route.for_underboss(conn, settings) if model is None else None
    observe.begin_agent(
        settings.data_dir,
        hit_id=hit_id,
        role="underboss",
        kind="scripted" if model is not None else (route.kind if route else "local"),
        local_model=settings.crews.local.model,
        claude_model=settings.crews.claude.model,
        api_model=settings.crews.claude.api_model,
    )
    if route is not None and route.kind == "claude_code" and not fallback:
        return _run_on_claude_code(ctx)
    if model is None and not fallback:
        from borgata.underboss.agent.tools import ALL

        model = make_model(ctx, route).bind_tools([t.schema() for t in ALL])
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    saver = SqliteSaver(
        sqlite3.connect(settings.data_dir / "checkpoints.db", check_same_thread=False)
    )
    graph = build_graph(ctx, model, saver)
    out = graph.invoke(
        {}, {"configurable": {"thread_id": "underboss"}, "recursion_limit": STEPS * 3 + 20}
    )
    summary = str(out.get("end_summary", ""))[:300] if isinstance(out, dict) else ""
    with transaction(conn):
        hits_repo.finish(
            conn,
            hit_id,
            status="succeeded",
            exit_reason=f"finished: {summary}",
            input_tokens=ctx.budget.used_tokens,
            result={"steps": ctx.budget.used_steps, "fallback": ctx.fallback},
        )
        ledger.write(conn, ctx.actor, "underboss_tick", detail={"hit": hit_id})
    return summary


def _run_on_claude_code(ctx: UnderbossContext) -> str:
    """One Underboss tick as a Claude Code session on Don's plan (D-049)."""
    spec = make_spec(ctx)
    ctx.conn.execute(
        "UPDATE hits SET crew = 'claude', model = ? WHERE id = ?",
        (agentcode.label(ctx.settings), ctx.hit_id),
    )
    result = agentcode.run(
        ctx.settings,
        role="underboss",
        hit_id=ctx.hit_id,
        system_prompt=spec.system_prompt(),
        brief=spec.brief(),
        timeout_s=SECONDS + 60,
    )
    if result.ok:
        summary, mode = result.summary or "tick ended", "agent"
    else:
        spec.ledger("agent_model_error", {"error": str(result.detail.get("error"))[:300]})
        summary, mode = f"fallback: {spec.fallback()}", "fallback"
    spec.wrap_up({"end_summary": summary, "mode": mode})  # type: ignore[typeddict-item]
    with transaction(ctx.conn):
        hits_repo.finish(
            ctx.conn,
            ctx.hit_id,
            status="succeeded",
            exit_reason=f"finished: {summary[:280]}",
            result={"steps": ctx.budget.used_steps, "fallback": mode == "fallback", "via": "code"},
        )
        ledger.write(ctx.conn, ctx.actor, "underboss_tick", detail={"hit": ctx.hit_id})
    return summary[:300]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="borgata-underboss-runner")
    parser.add_argument("hit_id")
    parser.add_argument("--settings-json", default=None)
    args = parser.parse_args(argv)
    log.configure()
    settings = (
        Settings.model_validate_json(args.settings_json) if args.settings_json else load_settings()
    )
    hit_dir = settings.hits_dir / args.hit_id
    hit_dir.mkdir(parents=True, exist_ok=True)
    (hit_dir / "runner.pid").write_text(str(os.getpid()))
    conn = connect(settings.db_path)
    try:
        run_tick(conn, settings, get_registry(), args.hit_id)
    except Exception:
        logger.exception("underboss_tick_failed", hit=args.hit_id)
        with transaction(conn):
            hits_repo.finish(conn, args.hit_id, status="failed", exit_reason="tick crashed")
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
