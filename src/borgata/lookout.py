"""The Lookout: a separate watchdog for the Underboss engine (docs/PROJECT.md §3, §8.6).

Deterministic, no LLM, and independent of the Underboss: it imports nothing from
`borgata.underboss` or `borgata.wire` (a test enforces this). It reads the engine's
heartbeat (family 'underboss_heartbeat') and sends a P1 if the heartbeat is stale, missing
while the engine is expected, or the database can't be read at all.

It has its own minimal sender (iMessage via osascript, then ntfy; optionally a FaceTime
ring) and its own dedupe over the `wires` table, with an in-process memory for when the
database is unusable. A locked database is waited on (busy timeout), never fatal.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import keyring
import keyring.errors
import structlog

from borgata.config import LookoutConfig, WireConfig
from borgata.db import ledger

log = structlog.get_logger(__name__)

HEARTBEAT_KEY = "underboss_heartbeat"
HEARTBEAT_DEDUPE = "lookout:heartbeat"
DB_DEDUPE = "lookout:db"
ACTOR = "lookout"

_SCRIPT = """on run argv
  set theHandle to item 1 of argv
  set theMessage to item 2 of argv
  tell application "Messages"
    set theService to 1st account whose service type = iMessage
    send theMessage to participant theHandle of theService
  end tell
end run"""
_HANDLE = re.compile(r"(\+?[0-9][0-9 ()-]{3,}|[^\s@-][^\s@]*@[^\s@]+\.[^\s@]+)")

# dedupe_key -> last successful send; survives a database that can't take a row.
_memory: dict[str, datetime] = {}


@dataclass(frozen=True)
class Alarm:
    dedupe_key: str
    text: str


def run_once(
    db_path: Path,
    now: datetime,
    cfg: LookoutConfig,
    wire: WireConfig | None = None,
) -> bool:
    """One look. True if the Lookout raised an alarm (sent, suppressed or failed)."""
    wire = wire or WireConfig()
    conn: sqlite3.Connection | None = None
    try:
        conn = _open(db_path, cfg)
        # `borgata stop` means Don stopped the family on purpose: a quiet engine is expected.
        alarm = None if _stopped(conn) else _check(_heartbeat(conn), now, cfg)
    except sqlite3.Error as exc:
        log.error("lookout_db_unreadable", error=type(exc).__name__)
        alarm = Alarm(
            DB_DEDUPE,
            f"Borgata P1 (Lookout): the database can't be read "
            f"({type(exc).__name__}). The family is blind.",
        )
    try:
        if alarm is not None:
            _raise(conn, alarm, now, wire)
    finally:
        if conn is not None:
            conn.close()
    return alarm is not None


def run(
    db_path: Path,
    interval_s: float = 60.0,
    cfg: LookoutConfig | None = None,
    wire: WireConfig | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    ticks: int | None = None,
) -> None:
    """Look every `interval_s` seconds, forever (or `ticks` times). Never dies on an error."""
    cfg = cfg or LookoutConfig()
    done = 0
    while ticks is None or done < ticks:
        try:
            run_once(db_path, datetime.now(UTC), cfg, wire)
        except Exception:  # the watchdog must keep watching
            log.exception("lookout_tick_failed")
        done += 1
        if ticks is None or done < ticks:
            sleep(interval_s)


# --- the look ----------------------------------------------------------------------------


def _open(db_path: Path, cfg: LookoutConfig) -> sqlite3.Connection:
    """Open an existing database read-write; never create one (a missing DB is a P1)."""
    if not db_path.is_file():
        raise sqlite3.OperationalError("database file missing")
    conn = sqlite3.connect(
        db_path.resolve().as_uri() + "?mode=rw",
        uri=True,
        timeout=cfg.busy_timeout_s,
        isolation_level=None,
    )
    conn.execute(f"PRAGMA busy_timeout = {int(cfg.busy_timeout_s * 1000)}")
    return conn


def _heartbeat(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM family WHERE key = ?", (HEARTBEAT_KEY,)).fetchone()
    return row[0] if row else None


def _stopped(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM family WHERE key = 'stopped'").fetchone()
    return bool(row) and row[0] == "1"


def _check(heartbeat: str | None, now: datetime, cfg: LookoutConfig) -> Alarm | None:
    if heartbeat is None:
        if not cfg.expect_engine:
            return None
        return Alarm(
            HEARTBEAT_DEDUPE,
            "Borgata P1 (Lookout): no Underboss heartbeat on record. The engine isn't running.",
        )
    try:
        beat = _utc(datetime.fromisoformat(heartbeat))
    except ValueError:
        return Alarm(HEARTBEAT_DEDUPE, "Borgata P1 (Lookout): the Underboss heartbeat is garbled.")
    quiet = _utc(now) - beat
    if quiet <= timedelta(minutes=cfg.stale_minutes):
        return None
    return Alarm(
        HEARTBEAT_DEDUPE,
        f"Borgata P1 (Lookout): the Underboss engine has been quiet for "
        f"{quiet.total_seconds() / 60:.0f} min (last heartbeat {beat:%H:%M} UTC).",
    )


# --- the Lookout's own sender ------------------------------------------------------------


def _raise(conn: sqlite3.Connection | None, alarm: Alarm, now: datetime, wire: WireConfig) -> None:
    if _recently_sent(conn, alarm.dedupe_key, now, wire.dedupe_hours):
        _record(conn, alarm, "none", "suppressed", now)
        return
    channel = _deliver(alarm.text, wire)
    if "facetime" in wire.wake_channels:
        _facetime(wire.imessage_to, wire.send_timeout_s)
    _record(conn, alarm, channel or "none", "sent" if channel else "failed", now)


def _deliver(message: str, wire: WireConfig) -> str | None:
    """iMessage, then ntfy; each tried twice. The name of the channel that delivered."""
    senders: list[tuple[str, Callable[[], bool]]] = [
        ("imessage", lambda: _imessage(wire.imessage_to, message, wire.send_timeout_s)),
        ("ntfy", lambda: _ntfy(wire.ntfy_server, message, wire.send_timeout_s)),
    ]
    for name, attempt in senders:
        for _ in range(2):
            if attempt():
                return name
            log.warning("lookout_channel_failed", channel=name)
    return None


def _imessage(handle: str, message: str, timeout: float) -> bool:
    if not _HANDLE.fullmatch(handle.strip()):
        return False
    argv = ["osascript", "-e", _SCRIPT, handle.strip(), message]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _facetime(handle: str, timeout: float) -> bool:
    if not _HANDLE.fullmatch(handle.strip()):
        return False
    compact = "".join(ch for ch in handle.strip() if ch not in " ()-")
    argv = ["open", "facetime-audio://" + quote(compact, safe="+@.")]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _ntfy(server: str, message: str, timeout: float) -> bool:
    try:
        topic = keyring.get_password("borgata", "ntfy_topic")
    except keyring.errors.KeyringError:
        return False
    if not topic:
        return False
    request = urllib.request.Request(
        server.rstrip("/") + "/" + quote(topic, safe=""),
        data=message.encode("utf-8"),
        method="POST",
        headers={"Title": "Borgata P1 (Lookout)", "Priority": "urgent", "Tags": "rotating_light"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return 200 <= int(resp.status) < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False  # never log the URL: it carries the topic


def _recently_sent(conn: sqlite3.Connection | None, key: str, now: datetime, hours: float) -> bool:
    cutoff = _utc(now) - timedelta(hours=hours)
    remembered = _memory.get(key)
    if remembered is not None and remembered > cutoff:
        return True
    if conn is None:
        return False
    try:
        row = conn.execute(
            "SELECT MAX(created_at) FROM wires WHERE dedupe_key = ? AND status = 'sent'", (key,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and row[0]) and _utc(datetime.fromisoformat(row[0])) > cutoff


def _record(
    conn: sqlite3.Connection | None, alarm: Alarm, channel: str, status: str, now: datetime
) -> None:
    if status == "sent":
        _memory[alarm.dedupe_key] = _utc(now)
    wire_id = "w-" + uuid.uuid4().hex[:10]
    detail = {"wire_id": wire_id, "channel": channel, "dedupe_key": alarm.dedupe_key}
    log.info("lookout_wire", status=status, **detail)
    if conn is None:
        return
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT INTO wires (id, level, channel, racket_id, dedupe_key, message, status, "
                "created_at) VALUES (?, 'P1', ?, NULL, ?, ?, ?, ?)",
                (wire_id, channel, alarm.dedupe_key, alarm.text, status, _iso(now)),
            )
            ledger.write(conn, ACTOR, f"wire_{status}", detail=detail)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    except sqlite3.Error as exc:
        log.error("lookout_wire_unrecorded", error=type(exc).__name__)


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _iso(moment: datetime) -> str:
    return _utc(moment).isoformat(timespec="milliseconds").replace("+00:00", "Z")
