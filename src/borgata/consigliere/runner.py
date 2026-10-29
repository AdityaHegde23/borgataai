"""One Consigliere tick in its own process: `python -m borgata.consigliere.runner <hit-id>`.

The Underboss engine spawns it (it never imports this module: the engine stays free of LLM
libraries). The tick either starts fresh or resumes the racket's interrupted thread:

- waiting on a Capo hit: if the hit is done, run vetting and resume with the result;
  otherwise there is nothing to do yet.
- waiting on a sit-down: resume with Don's answer once he has given one.

Checkpoints live in the racket's `.borgata/local/checkpoints.db`, separate from the Books' SQLite.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import structlog
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from borgata import agent_route, agentcode, log, observe
from borgata.config import Settings, load_settings
from borgata.consigliere.agent import bind, label_hit, make_model
from borgata.consigliere.context import Budget, TickContext
from borgata.consigliere.review import hit_finished, review_hit
from borgata.consigliere.shell import build_graph, make_spec
from borgata.consigliere.tools.base import pending
from borgata.db import family, ledger
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db import sitdowns as sitdowns_repo
from borgata.db.connection import connect
from borgata.db.tx import transaction
from borgata.dossier.store import local_dir
from borgata.models import Racket
from borgata.plugins.registry import Registry, get_registry

logger = structlog.get_logger(__name__)
RUNNER_PID = "runner.pid"
TICK_SECONDS = 15 * 60
TICK_TOKENS = 400_000
DISMISSED = (
    "(Don dismissed this question without answering: don't ask it again. Decide what you "
    "can yourself, or wait for him to add a task)"
)
CHECKPOINTS = "checkpoints.db"  # in the racket's .borgata/local/ (D-037)


@dataclass(frozen=True)
class TickOutcome:
    status: str  # finished | waiting | idle
    detail: str


def run_tick(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    model: Any = None,
    fallback: bool = False,
) -> TickOutcome:
    hit = hits_repo.get(conn, hit_id)
    if hit is None or hit.role != "consigliere" or not hit.racket_id:
        raise ValueError(f"no consigliere tick {hit_id!r}")
    racket = rackets_repo.get(conn, hit.racket_id)
    assert racket is not None
    with _racket_lock(racket) as held:
        if not held:  # another tick of this racket is still running: never two at once
            outcome = TickOutcome("waiting", "another tick of this racket is running")
            _finish_skipped(conn, hit_id, outcome)
            return outcome
        return _run_locked(conn, settings, registry, hit_id, racket, model=model, fallback=fallback)


@contextmanager
def _racket_lock(racket: Racket) -> Iterator[bool]:
    """An exclusive, non-blocking lock on the racket's .borgata/local/tick.lock. The OS drops
    it when the process dies, so a crashed tick never leaves the racket locked."""
    local = local_dir(racket.dossier_path)
    local.mkdir(parents=True, exist_ok=True)
    with (local / "tick.lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _finish_skipped(conn: sqlite3.Connection, hit_id: str, outcome: TickOutcome) -> None:
    with transaction(conn):
        hits_repo.finish(
            conn, hit_id, status="succeeded", exit_reason=f"{outcome.status}: {outcome.detail}"
        )


def tick_context(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    fallback: bool = False,
) -> TickContext:
    """The context one Consigliere tick is bound to (its racket, its budget)."""
    hit = hits_repo.get(conn, hit_id)
    if hit is None or hit.role != "consigliere" or not hit.racket_id:
        raise ValueError(f"no consigliere tick {hit_id!r}")
    racket = rackets_repo.get(conn, hit.racket_id)
    assert racket is not None
    limits = racket.settings.get("limits", {})
    steps = int(
        limits.get("consigliere_steps_per_tick") or settings.limits.consigliere_steps_per_tick
    )
    return TickContext(
        conn,
        settings,
        registry,
        racket,
        hit_id,
        Budget(steps, TICK_TOKENS, TICK_SECONDS),
        fallback=fallback,
    )


def _run_locked(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    racket: Racket,
    *,
    model: Any,
    fallback: bool,
) -> TickOutcome:
    limits = racket.settings.get("limits", {})
    steps = int(
        limits.get("consigliere_steps_per_tick") or settings.limits.consigliere_steps_per_tick
    )
    ctx = tick_context(conn, settings, registry, hit_id, fallback=fallback)
    route = agent_route.for_consigliere(conn, settings, racket) if model is None else None
    observe.begin_agent(
        settings.data_dir,
        hit_id=hit_id,
        role="consigliere",
        kind="scripted" if model is not None else (route.kind if route else "local"),
        local_model=settings.crews.local.model,
        claude_model=settings.crews.claude.model,
        api_model=settings.crews.claude.api_model,
    )
    if route is not None and route.kind == "claude_code" and not fallback:
        try:
            outcome = _run_on_claude_code(ctx)
        finally:
            with transaction(conn):
                family.put(conn, f"consigliere_last_tick:{racket.id}", _now())
        _finish(ctx, outcome)
        return outcome
    if model is None and not fallback:
        model = bind(make_model(ctx, route))
    # The Consigliere's memory is the racket's: it lives in <racket>/.borgata/ (D-037).
    local = local_dir(racket.dossier_path)
    local.mkdir(parents=True, exist_ok=True)
    saver = SqliteSaver(sqlite3.connect(local / CHECKPOINTS, check_same_thread=False))
    graph = build_graph(ctx, model, saver)
    config: dict[str, Any] = {
        "configurable": {"thread_id": racket.id},
        "recursion_limit": steps * 3 + 20,
    }
    try:
        outcome = _drive(ctx, graph, config)
    finally:
        with transaction(conn):
            family.put(conn, f"consigliere_last_tick:{racket.id}", _now())
    _finish(ctx, outcome)
    return outcome


def _run_on_claude_code(ctx: TickContext) -> TickOutcome:
    """One tick as a Claude Code session on Don's plan, with Borgata's tools over MCP
    (D-049). If Claude Code fails, the deterministic fallback runs, as on a dead model."""
    spec = make_spec(ctx)
    label_hit(ctx.conn, ctx.hit_id, "claude", agentcode.label(ctx.settings))
    brief = spec.brief()  # muster: reviews finished Capos, opens reviews, lists what can start
    result = agentcode.run(
        ctx.settings,
        role="consigliere",
        hit_id=ctx.hit_id,
        system_prompt=spec.system_prompt(),
        brief=brief,
        timeout_s=TICK_SECONDS + 60,
    )
    usage = result.detail.get("usage") or {}
    ctx.budget.used_tokens += int(usage.get("input_tokens") or 0) + int(
        usage.get("output_tokens") or 0
    )
    if result.ok:
        summary, mode = result.summary or "tick ended", "agent"
    else:
        spec.ledger("agent_model_error", {"error": str(result.detail.get("error"))[:300]})
        summary, mode = f"fallback: {spec.fallback()}", "fallback"
    spec.wrap_up({"end_summary": summary, "mode": mode})  # type: ignore[typeddict-item]
    return TickOutcome("finished", summary[:300])


def _drive(ctx: TickContext, graph: Any, config: dict[str, Any]) -> TickOutcome:
    state = graph.get_state(config)
    if state.next:
        p = pending(ctx)
        if p and p.get("kind") == "capo":
            if not hit_finished(ctx, p["hit"]):
                return TickOutcome("waiting", f"Capo hit {p['hit']} still running")
            out = graph.invoke(Command(resume=review_hit(ctx, p["hit"])), config)
        elif p and p.get("kind") == "sitdown":
            sd = sitdowns_repo.get(ctx.conn, p["sitdown"])
            if sd is not None and sd.status == "cancelled":  # deleted task or dismissed question
                job = jobs_repo.get(ctx.conn, sd.job_id) if sd.job_id else None
                answer = (
                    "(Don deleted this task; drop it and don't recreate it)"
                    if job is not None and job.status == "cancelled"
                    else DISMISSED
                )
                out = graph.invoke(Command(resume=answer), config)
            elif sd is None or sd.status != "answered":
                return TickOutcome("waiting", f"sit-down {p['sitdown']} not answered yet")
            else:
                out = graph.invoke(Command(resume=sd.answer or ""), config)
        else:  # interrupted without a record (shouldn't happen): start a fresh tick
            out = graph.invoke({}, config)
    else:
        out = graph.invoke({}, config)
    interrupts = out.get("__interrupt__") if isinstance(out, dict) else None
    if interrupts:
        value = interrupts[0].value
        return TickOutcome(
            "waiting", f"paused on {value.get('kind')} {value.get('hit') or value.get('sitdown')}"
        )
    return TickOutcome("finished", str(out.get("end_summary", ""))[:300])


def _finish(ctx: TickContext, outcome: TickOutcome) -> None:
    with transaction(ctx.conn):
        hits_repo.finish(
            ctx.conn,
            ctx.hit_id,
            status="succeeded",
            exit_reason=f"{outcome.status}: {outcome.detail}"[:300],
            input_tokens=ctx.budget.used_tokens,
            result={
                "steps": ctx.budget.used_steps,
                "fallback": ctx.fallback,
                "outcome": outcome.status,
            },
        )
        ledger.write(
            ctx.conn,
            ctx.actor,
            "consigliere_tick",
            racket_id=ctx.racket.id,
            detail={"hit": ctx.hit_id, "outcome": outcome.status, "steps": ctx.budget.used_steps},
        )


def _now() -> str:
    from borgata.clock import now_iso

    return now_iso()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="borgata-consigliere-runner")
    parser.add_argument("hit_id")
    parser.add_argument("--settings-json", default=None)
    args = parser.parse_args(argv)
    log.configure()
    settings = (
        Settings.model_validate_json(args.settings_json) if args.settings_json else load_settings()
    )
    hit_dir = settings.hits_dir / args.hit_id
    hit_dir.mkdir(parents=True, exist_ok=True)
    (hit_dir / RUNNER_PID).write_text(str(os.getpid()))
    conn = connect(settings.db_path)
    try:
        outcome = run_tick(conn, settings, get_registry(), args.hit_id)
        logger.info("consigliere_tick", hit=args.hit_id, outcome=outcome.status)
    except Exception:
        logger.exception("consigliere_tick_failed", hit=args.hit_id)
        with transaction(conn):
            hits_repo.finish(conn, args.hit_id, status="failed", exit_reason="tick crashed")
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
