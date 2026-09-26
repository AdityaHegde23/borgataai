"""The Bank: whether Claude-crew work may run (DECISIONS D-004). Deterministic, no LLM.

Claude Code reports the plan's own usage on every stream-json run (`rate_limit_event`):
seven-day and five-hour utilization and when they reset. We keep the latest reading and
derive a switch from it; no spend accounting.

Family state:
- `bank`        "open" | "closed" (the Books show and flip this)
- `bank_detail` JSON {by, reason, reopen_at} for a closed Bank
- `bank_usage`  JSON {seven_day, five_hour, status, at} from the latest Claude hit
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from borgata.clock import now_iso
from borgata.config import EngineSettings
from borgata.db import family, ledger

ACTOR = "underboss"


@dataclass(frozen=True)
class BankState:
    open: bool
    reason: str | None
    reopen_at: str | None
    seven_day: float | None  # utilization 0..1, if known

    def allows_upgrade(self, cfg: EngineSettings) -> bool:
        return self.open and (self.seven_day is None or self.seven_day < cfg.upgrade_ceiling)


def state(conn: sqlite3.Connection) -> BankState:
    usage = family.get_json(conn, "bank_usage") or {}
    seven = (usage.get("seven_day") or {}).get("utilization")
    if family.get(conn, "bank", "open") != "closed":
        return BankState(True, None, None, seven)
    detail = family.get_json(conn, "bank_detail") or {}
    return BankState(False, detail.get("reason"), detail.get("reopen_at"), seven)


def close(conn: sqlite3.Connection, *, by: str, reason: str, reopen_at: str | None = None) -> None:
    family.put(conn, "bank", "closed")
    family.put_json(conn, "bank_detail", {"by": by, "reason": reason, "reopen_at": reopen_at})
    ledger.write(conn, by, "bank_closed", detail={"reason": reason, "reopen_at": reopen_at})


def open_(conn: sqlite3.Connection, *, by: str, reason: str) -> None:
    family.put(conn, "bank", "open")
    family.delete(conn, "bank_detail")
    ledger.write(conn, by, "bank_opened", detail={"reason": reason})


def observe(conn: sqlite3.Connection, info: dict[str, Any], cfg: EngineSettings) -> None:
    """Record a `rate_limit_info` payload from a Claude hit and close the Bank if needed."""
    windows = info.get("unifiedWindows") or {}
    usage = {
        "status": info.get("status"),
        "seven_day": windows.get("seven_day"),
        "five_hour": windows.get("five_hour"),
        "at": now_iso(),
    }
    family.put_json(conn, "bank_usage", usage)
    seven = windows.get("seven_day") or {}
    util = seven.get("utilization")
    if not state(conn).open:
        return
    if info.get("status") == "rejected":
        limited = windows.get(info.get("rateLimitType") or "", {}) or seven
        close(conn, by=ACTOR, reason="plan limit reached", reopen_at=_iso(limited.get("resetsAt")))
    elif isinstance(util, int | float) and util >= cfg.bank_close_at:
        close(
            conn,
            by=ACTOR,
            reason=f"weekly utilization {util:.0%} ≥ {cfg.bank_close_at:.0%}",
            reopen_at=_iso(seven.get("resetsAt")),
        )


def limit_hit(conn: sqlite3.Connection, cfg: EngineSettings, now: datetime) -> None:
    """A Claude hit failed on a usage limit without a reset time: close for a cool-down."""
    if state(conn).open:
        reopen = (now + timedelta(hours=cfg.bank_cooldown_h)).isoformat().replace("+00:00", "Z")
        close(conn, by=ACTOR, reason="usage limit error from a Claude hit", reopen_at=reopen)


def maybe_reopen(conn: sqlite3.Connection, now: datetime) -> bool:
    """Reopen a Bank the engine closed once its reopen time has passed. Don's closes stay."""
    if state(conn).open:
        return False
    detail = family.get_json(conn, "bank_detail") or {}
    reopen_at = detail.get("reopen_at")
    if detail.get("by") == "don" or not reopen_at:
        return False
    if datetime.fromisoformat(reopen_at.replace("Z", "+00:00")) > now:
        return False
    open_(conn, by=ACTOR, reason="limit window reset")
    return True


def _iso(epoch: object) -> str | None:
    if not isinstance(epoch, int | float):
        return None
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z")
