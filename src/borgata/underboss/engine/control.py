"""Actions Don (CLI/Books) and the engine share: kill hits, lay low, pause/resume rackets."""

from __future__ import annotations

import contextlib
import os
import signal
import sqlite3
import time

from borgata.capo.dispatcher import KillReason, request_kill
from borgata.config import Settings
from borgata.db import family, ledger
from borgata.db import hits as hits_repo
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction


def kill_hit(
    conn: sqlite3.Connection, settings: Settings, hit_id: str, reason: KillReason, *, actor: str
) -> bool:
    hit = hits_repo.get(conn, hit_id)
    if hit is None or hit.status not in ("queued", "running"):
        return False
    with transaction(conn):
        ledger.write(
            conn,
            actor,
            "hit_kill_requested",
            racket_id=hit.racket_id,
            job_id=hit.job_id,
            detail={"hit": hit_id, "reason": reason},
        )
    request_kill(settings, hit_id, reason, hit.pid if hit.status == "running" else None)
    return True


def lay_low(
    conn: sqlite3.Connection, settings: Settings, *, on: bool, now: bool, actor: str
) -> list[str]:
    """Global pause. With `now`, running hits are killed (jobs go back to ready)."""
    with transaction(conn):
        family.put(conn, "lying_low", "1" if on else "0")
        ledger.write(conn, actor, "lay_low" if on else "rise", detail={"now": now})
    killed: list[str] = []
    if on and now:
        for hit in hits_repo.with_status(conn, "running"):
            if kill_hit(conn, settings, hit.id, "lay_low", actor=actor):
                killed.append(hit.id)
    return killed


def set_paused(conn: sqlite3.Connection, racket_id: str, paused: bool, *, actor: str) -> bool:
    with transaction(conn):
        racket = rackets_repo.get(conn, racket_id)
        if racket is None or racket.status == "archived":
            return False
        rackets_repo.set_status(conn, racket_id, "paused" if paused else "active")
        ledger.write(
            conn, actor, "racket_paused" if paused else "racket_resumed", racket_id=racket_id
        )
    return True


# --------------------------------------------------------------------- stop / start


def stand_down(
    conn: sqlite3.Connection, settings: Settings, *, actor: str = "don"
) -> dict[str, int]:
    """`borgata stop`: hold everything so it can resume later (the daemons are stopped by the
    caller). Nothing is lost: Capo jobs go back to `ready` without counting an attempt and
    their sessions are resumed on start; agent ticks keep their checkpoints."""
    with transaction(conn):
        if family.get(conn, "stopped") != "1":
            family.put(conn, "lying_low_before_stop", family.get(conn, "lying_low", "0") or "0")
        family.put(conn, "stopped", "1")
        family.put(conn, "lying_low", "1")
        ledger.write(conn, actor, "family_stopped")
    capos = ticks = 0
    for hit in hits_repo.with_status(conn, "running", "queued"):
        if hit.role == "capo":
            if hit.status == "queued":
                continue  # not started: it simply waits for start
            if kill_hit(conn, settings, hit.id, "lay_low", actor=actor):
                capos += 1
        elif _end_agent_tick(conn, settings, hit.id):
            ticks += 1
    return {"capo_hits": capos, "agent_ticks": ticks}


def _end_agent_tick(conn: sqlite3.Connection, settings: Settings, hit_id: str) -> bool:
    """Stop a Consigliere/Underboss tick process. Its LangGraph checkpoint stays, so the
    next tick resumes the thread; the hit row is closed here."""
    pid_file = settings.hits_dir / hit_id / "runner.pid"
    if pid_file.is_file():
        with contextlib.suppress(ValueError, ProcessLookupError, PermissionError):
            os.killpg(int(pid_file.read_text().strip()), signal.SIGTERM)
    with transaction(conn):
        hits_repo.finish(conn, hit_id, status="killed", exit_reason="killed: stopped")
    return True


def stand_up(conn: sqlite3.Connection, *, actor: str = "don") -> None:
    """`borgata start`: undo stand_down; lying low returns to what it was before the stop."""
    with transaction(conn):
        family.put(conn, "lying_low", family.get(conn, "lying_low_before_stop", "0") or "0")
        family.delete(conn, "lying_low_before_stop")
        family.delete(conn, "stopped")
        ledger.write(conn, actor, "family_started")


def wait_for_capos(conn: sqlite3.Connection, timeout_s: float = 20.0) -> int:
    """Give the Capo runners a moment to record their kill. Returns how many are still up
    (the engine's reconcile closes those on start)."""
    deadline = time.monotonic() + timeout_s
    while True:
        running = [h for h in hits_repo.with_status(conn, "running") if h.role == "capo"]
        if not running or time.monotonic() > deadline:
            return len(running)
        time.sleep(0.5)
