"""Queue ordering (§9): racket priority (boosted just after P1) → job priority → deadline → age.

Deterministic, no LLM. The starvation guard and the Underboss agent's `boost_racket` set a
family key `boost:<racket_id>` holding an ISO expiry time.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from borgata.db import family
from borgata.models import Job, Racket

_RANK = {"P1": 0.0, "P2": 2.0, "P3": 3.0, "P4": 4.0}
BOOSTED_RANK = 1.0
_FAR = "9999-12-31"


def boosted(conn: sqlite3.Connection, racket_id: str, now: datetime) -> bool:
    until = family.get(conn, f"boost:{racket_id}")
    if not until:
        return False
    return datetime.fromisoformat(until.replace("Z", "+00:00")) > now


def sort_key(racket: Racket, job: Job, *, is_boosted: bool) -> tuple[float, int, str, str]:
    rank = _RANK[racket.priority]
    if is_boosted:
        rank = min(rank, BOOSTED_RANK)
    deadline = racket.deadline or _FAR
    return (rank, job.priority, deadline, job.created_at)


def ordered(items: list[tuple[Racket, Job]], boosted_ids: set[str]) -> list[tuple[Racket, Job]]:
    return sorted(items, key=lambda rj: sort_key(rj[0], rj[1], is_boosted=rj[0].id in boosted_ids))
