from __future__ import annotations

import plistlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from borgata import cli, launchd
from borgata.config import Settings
from borgata.db.connection import connect
from tests.conftest import MIGRATIONS, MakeRepo

runner = CliRunner()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path, migrations_dir=MIGRATIONS)


@pytest.fixture(autouse=True)
def _use_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings, make_repo: MakeRepo) -> None:
    monkeypatch.setattr(cli, "_settings", lambda: settings)
    _run("db", "migrate")
    assert _run("enlist", str(make_repo("alpha")), "--yes")[0] == 0


def _run(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args))
    return result.exit_code, result.output


def _family(settings: Settings, key: str) -> str | None:
    row = connect(settings.db_path).execute("SELECT value FROM family WHERE key = ?", (key,))
    found = row.fetchone()
    return found[0] if found else None


def test_lay_low_and_back(settings: Settings) -> None:
    assert _run("lay-low") == (0, "lying low; killed 0 hits\n")
    assert _family(settings, "lying_low") == "1"
    assert _run("lay-low", "--off") == (0, "back to work\n")
    assert _family(settings, "lying_low") == "0"


def test_pause_and_resume(settings: Settings) -> None:
    assert _run("pause", "alpha") == (0, "paused alpha\n")
    status = connect(settings.db_path).execute("SELECT status FROM rackets").fetchone()[0]
    assert status == "paused"
    assert _run("resume", "alpha") == (0, "resumed alpha\n")
    assert _run("pause", "ghost")[0] == 1


def test_bank_commands(settings: Settings) -> None:
    assert _run("bank", "status") == (0, "bank open; weekly utilization unknown\n")
    assert _run("bank", "close") == (0, "bank closed\n")
    code, out = _run("bank", "status")
    assert "bank closed" in out and "closed by Don" in out
    assert _run("bank", "open") == (0, "bank open\n")


def test_underboss_once_writes_a_heartbeat(settings: Settings) -> None:
    code, _ = _run("underboss", "run", "--once")
    assert code == 0
    assert _family(settings, "underboss_heartbeat")


def test_launchd_render(settings: Settings) -> None:
    code, out = _run("launchd", "render")
    assert code == 0 and out.count("wrote") == 6
    plist = plistlib.loads((settings.home / "launchd" / "com.borgata.underboss.plist").read_bytes())
    assert plist["ProgramArguments"][-2:] == ["underboss", "run"]
    assert plist["KeepAlive"] is True
    assert plist["EnvironmentVariables"]["BORGATA_HOME"] == str(settings.home)
    recruiter = launchd.plists(settings)["recruiter"]
    assert recruiter["StartCalendarInterval"] == {"Hour": 7, "Minute": 0}
    digest = launchd.plists(settings)["jimmy-digest"]
    assert digest["ProgramArguments"][-2:] == ["jimmy", "digest"]
    assert digest["StartCalendarInterval"] == {"Hour": 3, "Minute": 30}
    assert "KeepAlive" not in digest
