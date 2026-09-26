"""Unit tests for every rule in underboss/engine/rules.py and the queue order."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from borgata.bank import BankState
from borgata.config import EngineSettings
from borgata.models import Job, Priority, Racket
from borgata.underboss.engine import queue, rules

CFG = EngineSettings()
NOW = datetime(2026, 9, 25, 12, tzinfo=UTC)
OPEN = BankState(True, None, None, 0.5)
OPEN_HIGH = BankState(True, None, None, 0.8)  # above the upgrade ceiling
CLOSED = BankState(False, "limit", None, 0.97)


def test_capo_lanes() -> None:
    lanes = rules.capo_lanes(["local"], CFG)
    assert (lanes.local, lanes.claude) == (0, 3)
    assert not lanes.free("local") and lanes.free("claude")
    assert lanes.take("claude").claude == 2
    assert rules.capo_lanes([], CFG).free("local")


def _route(**kw: object) -> rules.Route:
    args: dict[str, object] = {
        "crew": "local",
        "floor": "local",
        "priority": "P3",
        "allow_escalation": True,
        "bank": OPEN,
        "lanes": rules.Lanes(1, 3),
        "waited_min": 0.0,
        "cfg": CFG,
    }
    args.update(kw)
    return rules.route_queued(**args)  # type: ignore[arg-type]


BUSY_LOCAL = rules.Lanes(0, 3)


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({}, ("local", True, False)),
        ({"lanes": BUSY_LOCAL}, ("local", False, False)),
        ({"lanes": BUSY_LOCAL, "waited_min": 25.0}, ("claude", True, True)),  # upgrade
        ({"lanes": BUSY_LOCAL, "waited_min": 25.0, "bank": OPEN_HIGH}, ("local", False, False)),
        ({"lanes": BUSY_LOCAL, "waited_min": 25.0, "bank": CLOSED}, ("local", False, False)),
        (
            {"lanes": BUSY_LOCAL, "waited_min": 25.0, "allow_escalation": False},
            ("local", False, False),
        ),
        ({"lanes": rules.Lanes(0, 0), "waited_min": 25.0}, ("local", False, False)),
        ({"crew": "claude"}, ("claude", True, False)),
        ({"crew": "claude", "lanes": rules.Lanes(1, 0)}, ("claude", False, False)),
        ({"crew": "claude", "bank": CLOSED}, ("local", True, True)),  # optional Claude → local
        ({"crew": "claude", "floor": "claude", "bank": CLOSED}, ("claude", False, False)),  # waits
    ],
)
def test_route_queued(kw: dict[str, object], expected: tuple[str, bool, bool]) -> None:
    r = _route(**kw)
    assert (r.crew, r.start, r.changed) == expected


def test_stalled() -> None:
    assert rules.stalled(NOW - timedelta(minutes=11), NOW, CFG)
    assert not rules.stalled(NOW - timedelta(minutes=9), NOW, CFG)


def test_starving() -> None:
    assert rules.starving(NOW - timedelta(hours=7), NOW, CFG)
    assert not rules.starving(NOW - timedelta(hours=5), NOW, CFG)
    assert not rules.starving(None, NOW, CFG)


def test_stale() -> None:
    day = timedelta(hours=25)
    assert rules.stale(open_jobs=1, last_progress=NOW - day, oldest_open=None, now=NOW, cfg=CFG)
    assert rules.stale(open_jobs=1, last_progress=None, oldest_open=NOW - day, now=NOW, cfg=CFG)
    assert not rules.stale(open_jobs=0, last_progress=NOW - day, oldest_open=None, now=NOW, cfg=CFG)
    assert not rules.stale(
        open_jobs=1, last_progress=NOW - timedelta(hours=1), oldest_open=NOW - day, now=NOW, cfg=CFG
    )


def test_waited_minutes() -> None:
    assert rules.waited_minutes(NOW - timedelta(minutes=30), NOW) == 30


def _racket(rid: str, priority: str, deadline: str | None = None) -> Racket:
    return Racket(
        rid,
        rid,
        "generic",
        "github",
        Path("/r"),
        "c",
        "r",
        Path("/d"),
        priority=cast(Priority, priority),
        deadline=deadline,
    )


def _job(jid: str, rid: str, priority: int = 3, created: str = "2026-09-01") -> Job:
    return Job(jid, rid, jid, priority=priority, created_at=created)


def test_queue_order_priority_boost_job_priority_deadline_age() -> None:
    p1, p2, p3, p4 = (_racket(f"r{i}", f"P{i}") for i in range(1, 5))
    p3_deadline = _racket("r3d", "P3", deadline="2026-10-01")
    items = [
        (p4, _job("p4", "r4")),
        (p3, _job("p3-old", "r3", created="2026-08-01")),
        (p3, _job("p3-new", "r3", created="2026-09-10")),
        (p3, _job("p3-urgent", "r3", priority=1)),
        (p3_deadline, _job("p3-deadline", "r3d")),
        (p2, _job("p2", "r2")),
        (p1, _job("p1", "r1")),
    ]
    order = [j.id for _, j in queue.ordered(items, boosted_ids={"r4"})]
    assert order == ["p1", "p4", "p2", "p3-urgent", "p3-deadline", "p3-old", "p3-new"]
