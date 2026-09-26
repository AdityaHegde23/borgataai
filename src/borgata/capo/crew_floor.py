"""Crew floor (§10): the weakest crew code allows for a hit. Requests can only go up.

Escalation after failed attempts raises the floor too (capo/escalation.py); the Bank is
applied by the dispatcher and the engine.
"""

from __future__ import annotations

from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import Trade

_RANK: dict[CrewName, int] = {"local": 0, "claude": 1}


def floor(
    racket: Racket,
    job: Job,
    trade: Trade,
    diff_paths: list[str] | None = None,
    *,
    escalated: bool = False,
) -> CrewName:
    # config/underboss/priorities.md: P1 rackets always get the Claude crew (DECISIONS D-003).
    if escalated or racket.priority == "P1" or racket.crew == "claude" or job.critical:
        return "claude"
    if trade.crew_floor(job, diff_paths or []) == "claude":
        return "claude"
    return "local"


def clamp(requested: CrewName, minimum: CrewName) -> CrewName:
    return requested if _RANK[requested] >= _RANK[minimum] else minimum
