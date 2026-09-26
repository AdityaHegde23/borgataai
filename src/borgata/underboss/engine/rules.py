"""Engine loop rules (§9, §10; DECISIONS D-002/D-003/D-004). Pure functions, no I/O.

Each takes plain values so it can be unit-tested exhaustively; `loop.py` gathers the facts
from the database and applies the verdicts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from borgata.bank import BankState
from borgata.config import EngineSettings
from borgata.models import CrewName, Priority


@dataclass(frozen=True)
class Lanes:
    local: int
    claude: int

    def free(self, crew: CrewName) -> bool:
        return (self.local if crew == "local" else self.claude) > 0

    def take(self, crew: CrewName) -> Lanes:
        if crew == "local":
            return Lanes(self.local - 1, self.claude)
        return Lanes(self.local, self.claude - 1)


def capo_lanes(running: list[CrewName], cfg: EngineSettings) -> Lanes:
    """Free Capo slots per crew given the crews of the running Capo hits (D-002)."""
    return Lanes(
        cfg.local_capo_lanes - running.count("local"),
        cfg.claude_capo_lanes - running.count("claude"),
    )


@dataclass(frozen=True)
class Route:
    crew: CrewName
    start: bool  # False: stay queued this tick
    changed: bool


def route_queued(
    *,
    crew: CrewName,
    floor: CrewName,
    priority: Priority,
    allow_escalation: bool,
    bank: BankState,
    lanes: Lanes,
    waited_min: float,
    cfg: EngineSettings,
) -> Route:
    """Where a queued Capo hit should run, and whether it can start now (D-003, D-004)."""
    if crew == "claude":
        if bank.open:
            return Route("claude", lanes.free("claude"), False)
        if floor == "local":  # optional Claude work runs locally while the Bank is closed
            return Route("local", lanes.free("local"), True)
        return Route("claude", False, False)  # Claude-floor work waits for the Bank
    if lanes.free("local"):
        return Route("local", True, False)
    can_upgrade = (
        priority != "P1"
        and allow_escalation
        and waited_min >= cfg.upgrade_wait_min
        and bank.allows_upgrade(cfg)
        and lanes.free("claude")
    )
    if can_upgrade:
        return Route("claude", True, True)
    return Route("local", False, False)


def stalled(last_activity: datetime, now: datetime, cfg: EngineSettings) -> bool:
    """No output and no turf change for `stall_min` (§9)."""
    return now - last_activity > timedelta(minutes=cfg.stall_min)


def starving(oldest_ready: datetime | None, now: datetime, cfg: EngineSettings) -> bool:
    """Ready jobs that haven't been dispatched for `starvation_h` (§9)."""
    return oldest_ready is not None and now - oldest_ready > timedelta(hours=cfg.starvation_h)


def stale(
    *,
    open_jobs: int,
    last_progress: datetime | None,
    oldest_open: datetime | None,
    now: datetime,
    cfg: EngineSettings,
) -> bool:
    """Open jobs but no progress for `stale_racket_h` (§9). With no progress ever, the
    clock starts at the oldest open job."""
    if open_jobs == 0:
        return False
    since = last_progress or oldest_open
    return since is not None and now - since > timedelta(hours=cfg.stale_racket_h)


def waited_minutes(created: datetime, now: datetime) -> float:
    return (now - created).total_seconds() / 60
