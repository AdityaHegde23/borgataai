"""One Audience turn. Spawned as `python -m borgata.audience.turn`.

The engine never imports this module. Checkpoints use thread `audience`, so a
conversation does not resume a family tick.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from typing import Any

import structlog
from langgraph.checkpoint.sqlite import SqliteSaver

from borgata import agentcode, log, observe
from borgata.agentshell import Budget
from borgata.audience.turn.shell import build_graph, make_spec
from borgata.audience.turn.tools import audience_tools
from borgata.config import Settings, load_settings
from borgata.db import hits as hits_repo
from borgata.db import ledger
from borgata.db.connection import connect
from borgata.db.tx import transaction
from borgata.plugins.registry import Registry, get_registry
from borgata.underboss.agent.context import UnderbossContext

logger = structlog.get_logger(__name__)
STEPS = 6
TOKENS = 80_000
SECONDS = 3 * 60


def audience_context(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    fallback: bool = False,
) -> UnderbossContext:
    return UnderbossContext(
        conn,
        settings,
        registry,
        hit_id,
        Budget(STEPS, TOKENS, SECONDS),
        fallback=fallback,
    )


def run_turn(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    model: Any = None,
    fallback: bool = False,
) -> str:
    # The family switch skips a live model. A test's injected model still runs.
    if model is None and not fallback and not settings.engine.underboss_agent:
        fallback = True
    ctx = audience_context(conn, settings, registry, hit_id, fallback=fallback)
    from borgata import agent_route

    route = agent_route.for_underboss(conn, settings) if model is None else None
    observe.begin_agent(
        settings.data_dir,
        hit_id=hit_id,
        role="audience",
        kind="scripted" if model is not None else (route.kind if route else "local"),
        local_model=settings.crews.local.model,
        claude_model=settings.crews.claude.model,
        api_model=settings.crews.claude.api_model,
    )
    _claim_question(conn, hit_id)
    if route is not None and route.kind == "claude_code" and not ctx.fallback:
        return _run_on_claude_code(ctx)
    if model is None and not ctx.fallback:
        from borgata.audience.backends import thinks
        from borgata.underboss.agent.runner import make_model

        model = make_model(ctx, route, think=thinks(conn, settings)).bind_tools(
            [t.schema() for t in audience_tools().values()]
        )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    saver = SqliteSaver(
        sqlite3.connect(settings.data_dir / "checkpoints.db", check_same_thread=False)
    )
    graph = build_graph(ctx, model, saver)
    out = graph.invoke(
        {}, {"configurable": {"thread_id": "audience"}, "recursion_limit": STEPS * 3 + 20}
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
        ledger.write(conn, ctx.actor, "audience_turn", detail={"hit": hit_id})
    return summary


def _claim_question(conn: sqlite3.Connection, hit_id: str) -> None:
    """Note which hit answers the open question, so the Jimmy tab can join the two traces."""
    row = conn.execute(
        "SELECT id FROM questions WHERE status = 'open' AND channel = 'audience' "
        "ORDER BY created_at LIMIT 1"
    ).fetchone()
    if row is None:
        return
    with transaction(conn):
        conn.execute("UPDATE questions SET hit_id = ? WHERE id = ?", (hit_id, row["id"]))
    observe.tag(**{"borgata.question": str(row["id"])})


def _run_on_claude_code(ctx: UnderbossContext) -> str:
    spec = make_spec(ctx)
    ctx.conn.execute(
        "UPDATE hits SET crew = 'claude', model = ? WHERE id = ?",
        (agentcode.label(ctx.settings), ctx.hit_id),
    )
    result = agentcode.run(
        ctx.settings,
        role="audience",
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
        ledger.write(ctx.conn, ctx.actor, "audience_turn", detail={"hit": ctx.hit_id})
    return summary[:300]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="borgata-audience-turn")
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
        run_turn(conn, settings, get_registry(), args.hit_id)
    except Exception:
        logger.exception("audience_turn_failed", hit=args.hit_id)
        with transaction(conn):
            hits_repo.finish(conn, args.hit_id, status="failed", exit_reason="turn crashed")
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
