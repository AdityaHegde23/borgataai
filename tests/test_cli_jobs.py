from __future__ import annotations

import sqlite3

import pytest
from typer.testing import CliRunner

from borgata import cli
from borgata.config import Settings
from borgata.db.connection import connect
from tests.conftest import MakeRepo

runner = CliRunner()


@pytest.fixture(autouse=True)
def _use_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings, make_repo: MakeRepo) -> None:
    monkeypatch.setattr(cli, "_settings", lambda: settings)
    _run("db", "migrate")
    assert _run("enlist", str(make_repo("alpha")), "--yes")[0] == 0


def _run(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args))
    return result.exit_code, result.output


def _db(settings: Settings) -> sqlite3.Connection:
    return connect(settings.db_path)


def test_add_and_list(settings: Settings) -> None:
    assert _run("job", "list", "alpha") == (0, "no jobs for alpha\n")
    code, out = _run("job", "add", "alpha", "Fix login", "--priority", "1", "--critical")
    assert code == 0 and out.startswith("added j-") and out.endswith(" to alpha: Fix login\n")
    job_id = out.split()[1]
    code, out = _run("job", "list", "alpha")
    header, row = out.splitlines()
    assert header.split() == ["JOB", "PRI", "CRIT", "STATUS", "ATTEMPTS", "TITLE"]
    assert row.split() == [job_id, "1", "yes", "backlog", "0", "Fix", "login"]
    assert _run("job", "list", "alpha", "--status", "ready") == (0, "no jobs for alpha\n")
    db = _db(settings)
    assert db.execute("SELECT actor FROM ledger WHERE action = 'job_added'").fetchone()[0] == "don"
    assert (
        db.execute("SELECT job_id FROM whispers WHERE type = 'job_added'").fetchone()[0] == job_id
    )


def test_refusals(settings: Settings) -> None:
    assert _run("job", "add", "ghost", "x")[0] == 1
    assert _run("job", "list", "ghost")[0] == 1
    assert _run("job", "add", "alpha", "x", "--priority", "0")[0] != 0
    assert _run("job", "add", "alpha", "x", "--priority", "6")[0] != 0
    db = _db(settings)
    db.execute("UPDATE rackets SET status = 'archived'")
    code, out = _run("job", "add", "alpha", "x")
    assert code == 1 and "archived" in out
