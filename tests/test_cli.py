from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from borgata import cli
from borgata.config import Settings
from tests.conftest import MakeRacket

runner = CliRunner()


@pytest.fixture(autouse=True)
def _use_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr(cli, "_settings", lambda: settings)


def _run(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args))
    return result.exit_code, result.output


def test_commands_require_a_migrated_db() -> None:
    code, out = _run("roll-call")
    assert code == 1 and "borgata db migrate" in out


def test_phase0_flow(make_racket: MakeRacket, settings: Settings) -> None:
    make_racket("alpha")
    make_racket("broken", trade="cobol")

    assert _run("db", "migrate") == (0, "applied migrations: 001\n")
    assert _run("db", "migrate") == (0, "database is up to date\n")

    code, out = _run("recruit")
    assert code == 0
    assert "recruited  alpha (unblessed)" in out
    assert "unknown plugin 'cobol'" in out
    assert "1 recruited, 0 unchanged, 0 archived, 1 warnings" in out

    code, out = _run("roll-call")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split() == [
        "RACKET",
        "PRI",
        "BLESSED",
        "STATUS",
        "CREW",
        "TRADE",
        "FRONT",
        "JOBS",
        "HITS",
    ]
    assert lines[1].split() == [
        "alpha",
        "P3",
        "no",
        "active",
        "local",
        "generic",
        "github",
        "0",
        "0",
    ]

    assert _run("bless", "alpha") == (0, "blessed alpha\n")
    assert _run("bless", "alpha") == (0, "alpha is already blessed\n")
    assert _run("roll-call")[1].splitlines()[1].split()[2] == "yes"

    code, out = _run("bless", "ghost")
    assert code == 1 and "no racket 'ghost'" in out


def test_recruit_without_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tests.conftest import MIGRATIONS

    monkeypatch.setattr(
        cli, "_settings", lambda: Settings(home=tmp_path, migrations_dir=MIGRATIONS)
    )
    _run("db", "migrate")
    code, out = _run("recruit")
    assert code == 1 and "RACKETS_ROOT is not set" in out
