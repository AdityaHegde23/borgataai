"""Actions Don (CLI/Books) and the engine share: kill hits, lay low, pause/resume rackets."""

from __future__ import annotations

import sqlite3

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
