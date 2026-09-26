"""The Wire (docs/PROJECT.md §8.6): sender dedupe/fallback and the channel plugins.

Nothing here really sends: channels are fakes, and subprocess/urllib/keyring are patched.
"""

from __future__ import annotations

import sqlite3
import subprocess
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from borgata import cli, cli_wire
from borgata.config import Settings, WireConfig
from borgata.plugins.protocols import WireChannel
from borgata.plugins.registry import BUILTINS, Registry, get_registry
from borgata.wire import facetime, imessage, ntfy, sender
from borgata.wire.sender import send
from tests.conftest import MIGRATIONS

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_memory() -> None:
    sender._memory.clear()


@dataclass
class Script:
    """Per-channel canned results (popped per call; default False) and a call log."""

    results: dict[str, list[bool]] = field(default_factory=dict)
    calls: list[tuple[str, str, bool]] = field(default_factory=list)


class FakeRegistry(Registry):
    def __init__(self, script: Script, names: list[str]) -> None:
        super().__init__(builtins={"wire_channels": {n: "fake" for n in names}})  # type: ignore[arg-type]
        self.script = script

    def _factory(self, kind: Any, name: str) -> Callable[..., object]:
        script = self.script

        class Fake:
            def __init__(self, config: WireConfig) -> None:
                self.name = name
                self.config = config

            def send(self, message: str, *, urgent: bool) -> bool:
                script.calls.append((name, message, urgent))
                queue = script.results.get(name, [])
                if queue and queue[0] is None:  # type: ignore[comparison-overlap]
                    raise RuntimeError("boom")
                return queue.pop(0) if queue else False

        return Fake


def _send(conn: sqlite3.Connection, reg: Registry, **kw: Any) -> sender.WireOutcome:
    args: dict[str, Any] = {
        "level": "P1",
        "dedupe_key": "p1:test",
        "message": "hello",
        "racket_id": "alpha",
        "channels": ["imessage", "ntfy"],
        "urgent": False,
        "registry": reg,
        "now": NOW,
    }
    args.update(kw)
    return send(conn, **args)


def _wires(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    rows = conn.execute("SELECT status, channel, level FROM wires ORDER BY created_at, rowid")
    return [tuple(r) for r in rows]


def _ledger(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT actor, action FROM ledger WHERE action LIKE 'wire_%' ORDER BY id"
        )
    ]


# --- sender ------------------------------------------------------------------------------


def test_first_channel_success_wins(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True]})
    out = _send(db, FakeRegistry(script, ["imessage", "ntfy"]))
    assert (out.status, out.channel, out.recorded) == ("sent", "imessage", True)
    assert [c[0] for c in script.calls] == ["imessage"]
    assert _wires(db) == [("sent", "imessage", "P1")]
    assert _ledger(db) == [("underboss", "wire_sent")]


def test_retry_once_then_fall_back(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [False, False], "ntfy": [False, True]})
    out = _send(db, FakeRegistry(script, ["imessage", "ntfy"]), urgent=True)
    assert (out.status, out.channel) == ("sent", "ntfy")
    assert [c[0] for c in script.calls] == ["imessage", "imessage", "ntfy", "ntfy"]
    assert all(c[2] for c in script.calls)  # urgent passed through


def test_retry_succeeds_on_same_channel(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [False, True]})
    out = _send(db, FakeRegistry(script, ["imessage", "ntfy"]))
    assert out.channel == "imessage"
    assert [c[0] for c in script.calls] == ["imessage", "imessage"]


def test_all_channels_fail(db: sqlite3.Connection) -> None:
    script = Script()
    out = _send(db, FakeRegistry(script, ["imessage", "ntfy"]))
    assert (out.status, out.channel) == ("failed", "none")
    assert len(script.calls) == 4
    assert _wires(db) == [("failed", "none", "P1")]
    assert _ledger(db) == [("underboss", "wire_failed")]


def test_raising_or_unknown_channel_is_a_failure_not_a_crash(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [None], "ntfy": [True]})  # type: ignore[list-item]
    out = _send(
        db, FakeRegistry(script, ["imessage", "ntfy"]), channels=["nope", "imessage", "ntfy"]
    )
    assert out.channel == "ntfy"


def test_suppressed_within_window_then_resent_after(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True, True]})
    reg = FakeRegistry(script, ["imessage", "ntfy"])
    _send(db, reg)
    sender._memory.clear()  # prove the DB alone dedupes
    out = _send(db, reg, now=NOW + timedelta(hours=5, minutes=59))
    assert (out.status, out.channel) == ("suppressed", "none")
    assert len(script.calls) == 1
    out = _send(db, reg, now=NOW + timedelta(hours=6, minutes=1))
    assert out.status == "sent"
    assert [w[0] for w in _wires(db)] == ["sent", "suppressed", "sent"]
    assert [a for _, a in _ledger(db)] == ["wire_sent", "wire_suppressed", "wire_sent"]


def test_failed_wire_does_not_suppress_a_retry(db: sqlite3.Connection) -> None:
    script = Script(results={"ntfy": [False, False, True]})
    reg = FakeRegistry(script, ["imessage", "ntfy"])
    assert _send(db, reg).status == "failed"
    assert _send(db, reg, now=NOW + timedelta(minutes=1)).status == "sent"


def test_dedupe_is_per_key_and_window_configurable(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True, True, True]})
    reg = FakeRegistry(script, ["imessage"])
    _send(db, reg)
    assert _send(db, reg, dedupe_key="p1:other").status == "sent"
    cfg = WireConfig(dedupe_hours=1)
    assert _send(db, reg, now=NOW + timedelta(hours=2), config=cfg).status == "sent"


def test_info_goes_to_the_books_only(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True]})
    out = _send(db, FakeRegistry(script, ["imessage"]), level="info")
    assert (out.status, out.channel) == ("sent", "books")
    assert script.calls == []
    assert _wires(db) == [("sent", "books", "info")]


def test_urgent_rings_wake_channels(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True], "facetime": [True]})
    reg = FakeRegistry(script, ["imessage", "facetime"])
    out = _send(db, reg, urgent=True, wake_channels=["facetime"])
    assert out.rung == ("facetime",)
    assert [c[0] for c in script.calls] == ["imessage", "facetime"]
    detail = db.execute("SELECT detail FROM ledger WHERE action = 'wire_sent'").fetchone()[0]
    assert '"rung": ["facetime"]' in detail


def test_non_urgent_never_rings(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True], "facetime": [True]})
    reg = FakeRegistry(script, ["imessage", "facetime"])
    assert _send(db, reg, wake_channels=["facetime"]).rung == ()
    assert [c[0] for c in script.calls] == ["imessage"]


def test_unwritable_db_still_sends_and_dedupes_in_memory(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True, True]})
    reg = FakeRegistry(script, ["imessage"])
    db.execute("PRAGMA query_only = ON")
    out = _send(db, reg)
    assert (out.status, out.recorded) == ("sent", False)
    assert _send(db, reg, now=NOW + timedelta(minutes=1)).status == "suppressed"
    assert len(script.calls) == 1


def test_send_joins_an_open_transaction(db: sqlite3.Connection) -> None:
    script = Script(results={"imessage": [True]})
    db.execute("BEGIN IMMEDIATE")
    out = _send(db, FakeRegistry(script, ["imessage"]))
    db.execute("COMMIT")
    assert out.recorded and _wires(db) == [("sent", "imessage", "P1")]


# --- registry ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["imessage", "facetime", "ntfy"])
def test_builtin_channels_satisfy_protocol(name: str) -> None:
    assert name in BUILTINS["wire_channels"]
    channel = get_registry().get("wire_channels", name, WireConfig())
    assert isinstance(channel, WireChannel) and channel.name == name


# --- imessage ----------------------------------------------------------------------------


class _Proc:
    def __init__(self, returncode: int = 0) -> None:
        self.returncode = returncode
        self.stderr = ""


def _capture(monkeypatch: pytest.MonkeyPatch, module: Any, rc: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        assert kwargs.get("shell") is not True
        calls.append(argv)
        return _Proc(rc)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return calls


def test_imessage_passes_text_as_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture(monkeypatch, imessage)
    nasty = 'x" & (do shell script "rm -rf ~") & "'
    ok = imessage.IMessageChannel(WireConfig(imessage_to="+15551234567")).send(nasty, urgent=True)
    assert ok
    [argv] = calls
    assert argv[:2] == ["osascript", "-e"]
    assert argv[2] == imessage.SCRIPT and "on run argv" in argv[2]
    assert argv[3:] == ["+15551234567", nasty]
    assert nasty not in argv[2]


def test_imessage_unconfigured_fails_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture(monkeypatch, imessage)
    assert not imessage.IMessageChannel(WireConfig()).send("hi", urgent=False)
    assert not imessage.IMessageChannel(WireConfig(imessage_to="-e boom")).send("hi", urgent=False)
    assert calls == []


def test_imessage_nonzero_exit_or_timeout_is_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(monkeypatch, imessage, rc=1)
    channel = imessage.IMessageChannel(WireConfig(imessage_to="don@example.com"))
    assert not channel.send("hi", urgent=False)

    def timeout(*_a: Any, **_k: Any) -> None:
        raise subprocess.TimeoutExpired("osascript", 1)

    monkeypatch.setattr(imessage.subprocess, "run", timeout)
    assert not channel.send("hi", urgent=False)


@pytest.mark.parametrize(
    ("handle", "ok"),
    [
        ("+1 (555) 123-4567", True),
        ("don@example.com", True),
        ("", False),
        ("-x", False),
        ("not a handle", False),
    ],
)
def test_handle_validation(handle: str, ok: bool) -> None:
    assert imessage.valid_handle(handle) is ok


# --- facetime ----------------------------------------------------------------------------


def test_facetime_opens_audio_url(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture(monkeypatch, facetime)
    channel = facetime.FaceTimeChannel(WireConfig(imessage_to="+1 (555) 123-4567"))
    assert channel.send("ignored", urgent=True)
    assert calls == [["open", "facetime-audio://+15551234567"]]


def test_facetime_unconfigured_or_failed_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture(monkeypatch, facetime, rc=1)
    assert not facetime.FaceTimeChannel(WireConfig()).send("x", urgent=True)
    assert calls == []
    assert not facetime.FaceTimeChannel(WireConfig(imessage_to="d@e.com")).send("x", urgent=True)


# --- ntfy --------------------------------------------------------------------------------


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_a: object) -> None:
        return None


def test_ntfy_topic_comes_from_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str]] = []

    def get_password(service: str, key: str) -> str:
        asked.append((service, key))
        return "sekrit-topic"

    monkeypatch.setattr(ntfy.keyring, "get_password", get_password)
    assert ntfy.topic() == "sekrit-topic"
    assert asked == [("borgata", "ntfy_topic")]


def test_ntfy_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ntfy.keyring, "get_password", lambda *_a: "my topic")
    sent: list[tuple[urllib.request.Request, float]] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> _Resp:
        sent.append((request, timeout))
        return _Resp(200)

    monkeypatch.setattr(ntfy.urllib.request, "urlopen", urlopen)
    channel = ntfy.NtfyChannel(WireConfig(ntfy_server="https://ntfy.example/", send_timeout_s=7))
    assert channel.send("Borgata P1: hi", urgent=True)
    [(req, timeout)] = sent
    assert req.full_url == "https://ntfy.example/my%20topic"
    assert req.get_method() == "POST" and req.data == b"Borgata P1: hi"
    assert req.get_header("Priority") == "urgent" and timeout == 7
    assert channel.send("x", urgent=False)
    assert sent[1][0].get_header("Priority") == "high"


def test_ntfy_without_topic_or_on_error_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[object] = []
    monkeypatch.setattr(ntfy.urllib.request, "urlopen", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(ntfy.keyring, "get_password", lambda *_a: None)
    assert not ntfy.NtfyChannel().send("x", urgent=False)
    assert opened == []

    monkeypatch.setattr(ntfy.keyring, "get_password", lambda *_a: "t")

    def refuse(*_a: Any, **_k: Any) -> None:
        raise ntfy.urllib.error.URLError("refused")

    monkeypatch.setattr(ntfy.urllib.request, "urlopen", refuse)
    assert not ntfy.NtfyChannel().send("x", urgent=False)
    monkeypatch.setattr(ntfy.urllib.request, "urlopen", lambda *a, **k: _Resp(500))
    assert not ntfy.NtfyChannel().send("x", urgent=False)


def test_ntfy_keyring_error_is_no_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: Any) -> None:
        raise ntfy.keyring.errors.KeyringError("locked")

    monkeypatch.setattr(ntfy.keyring, "get_password", broken)
    assert ntfy.topic() is None


# --- CLI: borgata wire test --------------------------------------------------------------


def test_cli_wire_test(monkeypatch: pytest.MonkeyPatch, db: sqlite3.Connection, tmp_path: Path):
    settings = Settings(
        home=tmp_path, migrations_dir=MIGRATIONS, wire=WireConfig(channels=["imessage", "ntfy"])
    )
    script = Script(results={"imessage": [True], "ntfy": [False]})
    monkeypatch.setattr(cli_wire, "_settings", lambda: settings)
    monkeypatch.setattr(
        cli_wire, "get_registry", lambda: FakeRegistry(script, ["imessage", "ntfy"])
    )
    runner = CliRunner()
    result = runner.invoke(cli.app, ["wire", "test", "--channel", "imessage"])
    assert result.exit_code == 0 and "imessage   sent" in result.output
    result = runner.invoke(cli.app, ["wire", "test"])  # each configured channel
    assert result.exit_code == 1 and "ntfy       FAILED" in result.output
    assert [c[0] for c in script.calls] == ["imessage", "imessage", "ntfy"]
    rows = db.execute("SELECT channel, status, level FROM wires ORDER BY rowid").fetchall()
    assert [tuple(r) for r in rows] == [
        ("imessage", "sent", "info"),
        ("imessage", "failed", "info"),
        ("ntfy", "failed", "info"),
    ]
    n = db.execute("SELECT COUNT(*) FROM ledger WHERE actor = 'don' AND action = 'wire_test'")
    assert n.fetchone()[0] == 3
