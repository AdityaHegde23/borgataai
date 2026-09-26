"""`borgata old-jobs` and `borgata associates` commands."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from borgata import cli, cli_old_jobs
from borgata.config import Settings
from tests.conftest import MakeRepo
from tests.test_old_jobs import commit

runner = CliRunner()


@pytest.fixture(autouse=True)
def _use_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr(cli, "_settings", lambda: settings)
    monkeypatch.setattr(cli_old_jobs, "_settings", lambda: settings)


def _run(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args))
    return result.exit_code, result.output


def test_index_and_search(make_repo: MakeRepo) -> None:
    repo = make_repo("alpha")
    sha = commit(repo, "feat: add sales pipeline", {"adf/pipeline/sales.json": "{}"})
    commit(repo, "docs: readme", {"README.md": "hi"})
    assert _run("db", "migrate")[0] == 0
    assert _run("enlist", str(repo), "--yes")[0] == 0

    code, out = _run("old-jobs", "index", "alpha")
    assert code == 0, out
    assert "indexed 2 new commits for alpha" in out
    assert "indexed 0 new commits" in _run("old-jobs", "index", "alpha")[1]

    code, out = _run("old-jobs", "search", "alpha", "sales pipeline")
    assert code == 0 and sha[:10] in out and "adf/pipeline/sales.json" in out
    code, out = _run("old-jobs", "search", "alpha", "sales pipeline", "--contract")
    assert code == 0 and out.startswith("## Old jobs")
    assert "no similar past changes" in _run("old-jobs", "search", "alpha", "zzqqy")[1]


def test_unknown_racket(make_repo: MakeRepo) -> None:
    assert _run("db", "migrate")[0] == 0
    code, out = _run("old-jobs", "index", "nope")
    assert code == 1 and "no racket 'nope'" in out


def test_associates_list(settings: Settings, tmp_path: Path) -> None:
    assert "no associates registered" in _run("associates", "list")[1]
    settings.associates.registry = tmp_path / "associates.toml"
    settings.associates.registry.write_text(
        '[associates.web_search]\ncommand = "npx"\nargs = ["-y", "s"]\n'
        'env = ["SEARCH_API_KEY"]\negress = true\nnotes = "web"\n'
    )
    code, out = _run("associates", "list")
    assert code == 0
    header, row = out.splitlines()
    assert header.split() == ["ASSOCIATE", "EGRESS", "COMMAND", "ENV", "NOTES"]
    assert row.split() == ["web_search", "yes", "npx", "-y", "s", "SEARCH_API_KEY", "web"]
