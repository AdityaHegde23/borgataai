from __future__ import annotations

import pytest
from typer.testing import CliRunner

from borgata import cli
from borgata.config import Settings
from borgata.db.migrate import discover
from tests.conftest import MIGRATIONS, MakeRepo

runner = CliRunner()


@pytest.fixture(autouse=True)
def _use_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr(cli, "_settings", lambda: settings)


def _run(*args: str, stdin: str | None = None) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args), input=stdin)
    return result.exit_code, result.output


def test_commands_require_a_migrated_db() -> None:
    code, out = _run("roll-call")
    assert code == 1 and "borgata db migrate" in out


def test_phase0_flow(make_repo: MakeRepo) -> None:
    repo = make_repo("alpha")
    versions = ", ".join(f"{m.version:03d}" for m in discover(MIGRATIONS))
    assert _run("db", "migrate") == (0, f"applied migrations: {versions}\n")
    assert _run("db", "migrate") == (0, "database is up to date\n")
    assert "add one with `borgata enlist <path>`" in _run("roll-call")[1]

    code, out = _run("enlist", str(repo), "--yes")
    assert code == 0, out
    assert "enlisted alpha (unblessed)" in out
    assert "drop business docs in raw/" in out

    code, out = _run("roll-call")
    header, row = out.splitlines()
    assert header.split() == [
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
    assert row.split() == ["alpha", "P3", "no", "active", "local", "generic", "local", "0", "0"]

    assert _run("bless", "alpha") == (0, "blessed alpha\n")
    assert _run("bless", "alpha") == (0, "alpha is already blessed\n")
    assert _run("roll-call")[1].splitlines()[1].split()[2] == "yes"
    code, out = _run("bless", "ghost")
    assert code == 1 and "no racket 'ghost'" in out


def test_enlist_with_a_front_and_confirms(make_repo: MakeRepo) -> None:
    repo = make_repo("beta", remote="https://gitlab.example.com/me/x.git")
    _run("db", "migrate")
    code, out = _run("enlist", str(repo), "--id", "b", "--front", "azure_devops", stdin="y\n")
    assert code == 0, out
    assert "enlisted b (unblessed)" in out
    row = _run("roll-call")[1].splitlines()[1].split()
    assert (row[0], row[6]) == ("b", "azure_devops")


def test_enlist_stays_local_unless_told(make_repo: MakeRepo) -> None:
    repo = make_repo("gamma", remote="https://gitlab.example.com/me/x.git")
    _run("db", "migrate")
    code, out = _run("enlist", str(repo), "--yes")
    assert code == 0, out
    assert _run("roll-call")[1].splitlines()[1].split()[6] == "local"


def test_enlist_declined_writes_nothing(make_repo: MakeRepo) -> None:
    repo = make_repo("delta")
    _run("db", "migrate")
    code, _ = _run("enlist", str(repo), stdin="n\n")
    assert code == 1
    assert "add one with" in _run("roll-call")[1]


def test_enlist_reports_refusals(make_repo: MakeRepo) -> None:
    repo = make_repo("eps")
    _run("db", "migrate")
    code, out = _run("enlist", str(repo), "--yes", "--trade", "cobol")
    assert code == 1 and "cannot enlist: trade: unknown plugin 'cobol'" in out


def test_recruit_archives_vanished(make_repo: MakeRepo) -> None:
    import shutil

    repo = make_repo("zeta")
    _run("db", "migrate")
    _run("enlist", str(repo), "--yes")
    shutil.rmtree(repo)
    assert _run("recruit") == (0, "archived zeta (folder or git repo missing)\n1 archived\n")


def test_bless_creates_the_onboarding_job_once(make_repo: MakeRepo, settings: Settings) -> None:
    from borgata.db.connection import connect

    _run("db", "migrate")
    _run("enlist", str(make_repo("omega")), "--yes")
    _run("bless", "omega")
    _run("bless", "omega")
    rows = (
        connect(settings.db_path)
        .execute("SELECT title, status, source FROM jobs WHERE racket_id = 'omega'")
        .fetchall()
    )
    assert len(rows) == 1 and rows[0]["title"].startswith("Onboarding")
    assert (rows[0]["status"], rows[0]["source"]) == ("ready", "consigliere")
