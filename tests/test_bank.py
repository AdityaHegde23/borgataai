from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from borgata import bank
from borgata.config import EngineSettings
from borgata.db import family

CFG = EngineSettings()
NOW = datetime(2026, 9, 25, 12, tzinfo=UTC)
RESET = int((NOW + timedelta(days=2)).timestamp())


def _info(util: float, status: str = "allowed", five: float = 0.1) -> dict[str, object]:
    return {
        "status": status,
        "rateLimitType": "seven_day",
        "resetsAt": RESET,
        "unifiedWindows": {
            "seven_day": {"utilization": util, "resetsAt": RESET},
            "five_hour": {"utilization": five, "resetsAt": RESET - 3600},
        },
    }


def test_open_by_default_and_usage_recorded(db: sqlite3.Connection) -> None:
    assert bank.state(db).open
    bank.observe(db, _info(0.5), CFG)
    s = bank.state(db)
    assert s.open and s.seven_day == 0.5 and s.allows_upgrade(CFG)
    assert family.get(db, "bank") != "closed"


def test_high_utilization_closes_and_blocks_upgrades(db: sqlite3.Connection) -> None:
    bank.observe(db, _info(0.8), CFG)
    assert bank.state(db).open and not bank.state(db).allows_upgrade(CFG)
    bank.observe(db, _info(0.96), CFG)
    s = bank.state(db)
    assert not s.open and s.reopen_at and "96%" in (s.reason or "")
    assert family.get(db, "bank") == "closed"
    actions = [r["action"] for r in db.execute("SELECT action FROM ledger")]
    assert "bank_closed" in actions


def test_rejection_closes_until_reset_then_reopens(db: sqlite3.Connection) -> None:
    bank.observe(db, _info(0.6, status="rejected"), CFG)
    assert not bank.state(db).open
    assert not bank.maybe_reopen(db, NOW)
    assert bank.maybe_reopen(db, NOW + timedelta(days=3))
    assert bank.state(db).open


def test_dons_close_is_never_auto_reopened(db: sqlite3.Connection) -> None:
    bank.close(db, by="don", reason="closed by Don", reopen_at="2026-01-01T00:00:00Z")
    assert not bank.maybe_reopen(db, NOW + timedelta(days=30))
    bank.open_(db, by="don", reason="opened")
    assert bank.state(db).open


def test_limit_error_without_reset_uses_cooldown(db: sqlite3.Connection) -> None:
    bank.limit_hit(db, CFG, NOW)
    s = bank.state(db)
    assert not s.open
    assert not bank.maybe_reopen(db, NOW + timedelta(hours=2))
    assert bank.maybe_reopen(db, NOW + timedelta(hours=4))
