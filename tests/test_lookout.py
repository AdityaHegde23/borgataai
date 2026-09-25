"""The Lookout (docs/PROJECT.md §3, §8.6): heartbeat watch, its own sender, its own dedupe.

Nothing really sends: subprocess, urllib and keyring are patched.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from borgata import cli, cli_wire, lookout
from borgata.config import LookoutConfig, Settings, WireConfig
from tests.conftest import MIGRATIONS
from tests.test_import_rules import PKG, SRC, transitive_imports

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
CFG = LookoutConfig()
WIRE = WireConfig(imessage_to="+15551234567")


class _Proc:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode


class _Resp:
    status = 200

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_a: object) -> None:
        return None


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    lookout._memory.clear()
    monkeypatch.setattr(lookout.keyring, "get_password", lambda *_a: None)

    def no_network(*_a: Any, **_k: Any) -> None:
        raise AssertionError("unexpected network call")

    monkeypatch.setattr(lookout.urllib.request, "urlopen", no_network)


class Calls(list[list[str]]):
    """Captured subprocess argv; each call exits with `rc`."""

    rc = 0


@pytest.fixture
def osascript(monkeypatch: pytest.MonkeyPatch) -> Calls:
    calls = Calls()

    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        assert kwargs.get("shell") is not True
        calls.append(argv)
        return _Proc(calls.rc)

    monkeypatch.setattr(lookout.subprocess, "run", fake_run)
    return calls


def _db_path(db: sqlite3.Connection) -> Path:
    return Path(db.execute("PRAGMA database_list").fetchone()[2])


def _beat(db: sqlite3.Connection, at: datetime) -> None:
    db.execute(
        "INSERT OR REPLACE INTO family (key, value) VALUES ('underboss_heartbeat', ?)",
        (at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),),
    )


def _wires(db: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    rows = db.execute("SELECT dedupe_key, channel, status, level FROM wires ORDER BY created_at")
    return [tuple(r) for r in rows]


def test_fresh_heartbeat_is_quiet(db: sqlite3.Connection, osascript: Calls) -> None:
    _beat(db, NOW - timedelta(minutes=4))
    assert lookout.run_once(_db_path(db), NOW, CFG, WIRE) is False
    assert osascript == [] and _wires(db) == []


def test_stale_heartbeat_fires_over_imessage(db: sqlite3.Connection, osascript: Calls) -> None:
    _beat(db, NOW - timedelta(minutes=12))
    assert lookout.run_once(_db_path(db), NOW, CFG, WIRE) is True
    [argv] = osascript
    assert argv[:2] == ["osascript", "-e"] and "on run argv" in argv[2]
    assert argv[3] == "+15551234567"
    assert "quiet for 12 min" in argv[4] and argv[4] not in argv[2]
    assert _wires(db) == [("lookout:heartbeat", "imessage", "sent", "P1")]
    [(actor, action)] = db.execute(
        "SELECT actor, action FROM ledger WHERE action LIKE 'wire_%'"
    ).fetchall()
    assert (actor, action) == ("lookout", "wire_sent")


def test_missing_heartbeat_fires_only_when_engine_expected(
    db: sqlite3.Connection, osascript: Calls
) -> None:
    assert lookout.run_once(_db_path(db), NOW, LookoutConfig(expect_engine=False), WIRE) is False
    assert lookout.run_once(_db_path(db), NOW, CFG, WIRE) is True
    assert "no Underboss heartbeat" in osascript[0][4]


def test_stale_threshold_is_configurable(db: sqlite3.Connection, osascript: Calls):
    _beat(db, NOW - timedelta(minutes=8))
    assert lookout.run_once(_db_path(db), NOW, LookoutConfig(stale_minutes=10), WIRE) is False
    assert lookout.run_once(_db_path(db), NOW, CFG, WIRE) is True


def test_dedupe_suppresses_for_six_hours(db: sqlite3.Connection, osascript: Calls):
    path = _db_path(db)
    lookout.run_once(path, NOW, CFG, WIRE)
    lookout._memory.clear()  # prove the wires table alone dedupes
    lookout.run_once(path, NOW + timedelta(hours=1), CFG, WIRE)
    lookout.run_once(path, NOW + timedelta(hours=6, minutes=1), CFG, WIRE)
    assert [w[2] for w in _wires(db)] == ["sent", "suppressed", "sent"]
    assert len(osascript) == 2


def test_falls_back_to_ntfy(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, osascript: Calls
) -> None:
    osascript.rc = 1
    monkeypatch.setattr(lookout.keyring, "get_password", lambda s, k: f"{s}-{k}")
    sent: list[Any] = []

    def urlopen(request: Any, timeout: float) -> _Resp:
        sent.append(request)
        return _Resp()

    monkeypatch.setattr(lookout.urllib.request, "urlopen", urlopen)
    assert lookout.run_once(_db_path(db), NOW, CFG, WIRE)
    assert len(osascript) == 2  # tried, retried
    [req] = sent
    assert req.full_url == "https://ntfy.sh/borgata-ntfy_topic"
    assert req.get_header("Priority") == "urgent"
    assert _wires(db) == [("lookout:heartbeat", "ntfy", "sent", "P1")]


def test_all_channels_failing_is_recorded(db: sqlite3.Connection) -> None:
    # No handle, no topic: nothing can deliver.
    assert lookout.run_once(_db_path(db), NOW, CFG, WireConfig())
    assert _wires(db) == [("lookout:heartbeat", "none", "failed", "P1")]


def test_facetime_ring_when_configured(db: sqlite3.Connection, osascript: Calls):
    wire = WireConfig(imessage_to="+15551234567", wake_channels=["facetime"])
    lookout.run_once(_db_path(db), NOW, CFG, wire)
    assert osascript[-1] == ["open", "facetime-audio://+15551234567"]


def test_missing_database_is_a_p1(tmp_path: Path, osascript: Calls) -> None:
    path = tmp_path / "data" / "borgata.db"
    assert lookout.run_once(path, NOW, CFG, WIRE) is True
    assert "database can't be read" in osascript[0][4]
    assert not path.exists()  # the Lookout never creates a database


def test_unreadable_database_is_a_p1_deduped_in_memory(tmp_path: Path, osascript: Calls) -> None:
    path = tmp_path / "borgata.db"
    path.write_bytes(b"this is not a sqlite database at all" * 100)
    assert lookout.run_once(path, NOW, CFG, WIRE) is True
    assert lookout.run_once(path, NOW + timedelta(minutes=1), CFG, WIRE) is True
    assert len(osascript) == 1  # the second look was suppressed from memory
    assert "DatabaseError" in osascript[0][4]


def test_locked_database_still_alarms(db: sqlite3.Connection, osascript: Calls):
    _beat(db, NOW - timedelta(hours=1))
    db.execute("BEGIN IMMEDIATE")  # another writer holds the lock
    try:
        cfg = LookoutConfig(busy_timeout_s=0.1)
        assert lookout.run_once(_db_path(db), NOW, cfg, WIRE) is True
        assert len(osascript) == 1
        # The row couldn't be written, but memory still dedupes the next look.
        assert lookout.run_once(_db_path(db), NOW + timedelta(minutes=1), cfg, WIRE) is True
        assert len(osascript) == 1
    finally:
        db.execute("ROLLBACK")


def test_run_keeps_looking(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    looks: list[datetime] = []
    sleeps: list[float] = []

    def run_once(*args: Any) -> bool:
        looks.append(args[1])
        if len(looks) == 1:
            raise RuntimeError("boom")  # a bad look must not kill the watchdog
        return False

    monkeypatch.setattr(lookout, "run_once", run_once)
    lookout.run(tmp_path / "x.db", 42, CFG, WIRE, sleep=sleeps.append, ticks=3)
    assert len(looks) == 3 and sleeps == [42, 42]


def test_lookout_does_not_depend_on_the_underboss_or_the_wire() -> None:
    names = transitive_imports(PKG / "lookout.py", SRC)
    bad = [n for n in names if n.startswith(("borgata.underboss", "borgata.wire"))]
    assert bad == []
    assert "borgata.db.ledger" in names  # sanity: the walk really ran


def test_cli_lookout_run_once(
    monkeypatch: pytest.MonkeyPatch, db: sqlite3.Connection, tmp_path: Path, osascript: Calls
) -> None:
    settings = Settings(home=tmp_path, migrations_dir=MIGRATIONS, wire=WIRE)
    monkeypatch.setattr(cli_wire, "_settings", lambda: settings)
    _beat(db, datetime.now(UTC))
    result = CliRunner().invoke(cli.app, ["lookout", "run", "--once"])
    assert result.exit_code == 0 and result.output.endswith("all quiet\n")
    _beat(db, datetime.now(UTC) - timedelta(hours=1))
    result = CliRunner().invoke(cli.app, ["lookout", "run", "--once"])
    assert result.exit_code == 1 and result.output.endswith("alarm raised\n")
    assert len(osascript) == 1
