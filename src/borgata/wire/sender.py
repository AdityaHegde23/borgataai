"""The Wire's sender (docs/PROJECT.md §8.6): dedupe, channel fallback, one `wires` row.

- A wire whose `dedupe_key` was sent within the window is recorded as `suppressed`.
- P1: channels are tried in order, each retried once; the first success wins. For an
  urgent ("wake me") P1 the wake channels (e.g. FaceTime) are rung too, best effort.
- Info (non-P1) goes to the Books only: a `books` row, nothing leaves the machine.

Channels are WireChannel plugins resolved through the registry by name, each constructed
with the family's WireConfig. If the database can't take the `wires` row (e.g. it is
read-only), an in-process memory keeps dedupe working so a broken DB doesn't spam Don.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import structlog

from borgata.config import WireConfig
from borgata.db import ledger
from borgata.db.tx import transaction
from borgata.plugins.protocols import WireChannel
from borgata.plugins.registry import PluginError, Registry, get_registry

log = structlog.get_logger(__name__)

Level = Literal["P1", "info"]
WireStatus = Literal["sent", "suppressed", "failed"]
BOOKS = "books"
ATTEMPTS_PER_CHANNEL = 2  # the first try plus one retry

# dedupe_key -> last successful send, for when the DB can't record it.
_memory: dict[str, datetime] = {}


@dataclass(frozen=True)
class WireOutcome:
    wire_id: str
    status: WireStatus
    channel: str  # the channel that delivered, 'books', or 'none'
    rung: tuple[str, ...] = ()  # wake channels that rang
    recorded: bool = True  # False if the wires row couldn't be written


def send(
    conn: sqlite3.Connection,
    *,
    level: Level,
    dedupe_key: str,
    message: str,
    racket_id: str | None,
    channels: Sequence[str],
    urgent: bool,
    wake_channels: Sequence[str] = (),
    config: WireConfig | None = None,
    registry: Registry | None = None,
    now: datetime | None = None,
    actor: str = "underboss",
) -> WireOutcome:
    """Send one wire (or suppress or book it) and record it. Never raises for a channel."""
    cfg = config or WireConfig()
    moment = now or datetime.now(UTC)
    if _recently_sent(conn, dedupe_key, moment, cfg.dedupe_hours):
        return _record(
            conn,
            level,
            BOOKS if level == "info" else "none",
            racket_id,
            dedupe_key,
            message,
            "suppressed",
            moment,
            actor,
        )
    if level == "info":
        return _record(conn, level, BOOKS, racket_id, dedupe_key, message, "sent", moment, actor)
    reg = registry or get_registry()
    delivered = _first_success(reg, channels, cfg, message, urgent)
    rung = _ring(reg, wake_channels, cfg, message) if urgent else ()
    status: WireStatus = "sent" if delivered else "failed"
    return _record(
        conn,
        level,
        delivered or "none",
        racket_id,
        dedupe_key,
        message,
        status,
        moment,
        actor,
        rung=rung,
    )


def _first_success(
    reg: Registry, names: Sequence[str], cfg: WireConfig, message: str, urgent: bool
) -> str | None:
    for name in names:
        channel = _channel(reg, name, cfg)
        if channel is None:
            continue
        for attempt in range(1, ATTEMPTS_PER_CHANNEL + 1):
            if _try(channel, message, urgent):
                return name
            log.warning("wire_channel_failed", channel=name, attempt=attempt)
    return None


def _ring(reg: Registry, names: Sequence[str], cfg: WireConfig, message: str) -> tuple[str, ...]:
    rung: list[str] = []
    for name in names:
        channel = _channel(reg, name, cfg)
        if channel is not None and _try(channel, message, True):
            rung.append(name)
    return tuple(rung)


def _channel(reg: Registry, name: str, cfg: WireConfig) -> WireChannel | None:
    try:
        return cast(WireChannel, reg.get("wire_channels", name, cfg))
    except PluginError as exc:
        log.error("wire_channel_unavailable", channel=name, error=str(exc))
        return None


def _try(channel: WireChannel, message: str, urgent: bool) -> bool:
    try:
        return bool(channel.send(message, urgent=urgent))
    except Exception as exc:  # a channel plugin must never take the engine down
        log.error("wire_channel_error", channel=channel.name, error=type(exc).__name__)
        return False


def _recently_sent(conn: sqlite3.Connection, dedupe_key: str, now: datetime, hours: float) -> bool:
    cutoff = now - timedelta(hours=hours)
    remembered = _memory.get(dedupe_key)
    if remembered is not None and remembered > cutoff:
        return True
    try:
        row = conn.execute(
            "SELECT MAX(created_at) FROM wires WHERE dedupe_key = ? AND status = 'sent'",
            (dedupe_key,),
        ).fetchone()
    except sqlite3.Error as exc:
        log.error("wire_dedupe_unreadable", error=type(exc).__name__)
        return False
    last = row[0] if row else None
    return last is not None and datetime.fromisoformat(last) > cutoff


def _record(
    conn: sqlite3.Connection,
    level: Level,
    channel: str,
    racket_id: str | None,
    dedupe_key: str,
    message: str,
    status: WireStatus,
    now: datetime,
    actor: str,
    *,
    rung: tuple[str, ...] = (),
) -> WireOutcome:
    wire_id = "w-" + uuid.uuid4().hex[:10]
    detail: dict[str, Any] = {
        "wire_id": wire_id,
        "level": level,
        "channel": channel,
        "dedupe_key": dedupe_key,
    }
    if rung:
        detail["rung"] = list(rung)
    row = (wire_id, level, channel, racket_id, dedupe_key, message, status, _iso(now))
    try:
        # Join the caller's transaction if there is one (better: send outside of one).
        with nullcontext() if conn.in_transaction else transaction(conn):
            conn.execute(
                "INSERT INTO wires (id, level, channel, racket_id, dedupe_key, message, status, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
            ledger.write(conn, actor, f"wire_{status}", racket_id=racket_id, detail=detail)
        recorded = True
    except sqlite3.Error as exc:
        log.error("wire_unrecorded", wire_id=wire_id, status=status, error=type(exc).__name__)
        recorded = False
    if status == "sent":
        _memory[dedupe_key] = now
    log.info("wire", **detail, status=status, recorded=recorded)
    return WireOutcome(wire_id, status, channel, rung, recorded)


def _iso(moment: datetime) -> str:
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
