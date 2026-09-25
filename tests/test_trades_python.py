"""The `python` trade: detected tools, uv prefix, sit-down triggers."""

from __future__ import annotations

from pathlib import Path

from borgata.plugins.protocols import Trade
from borgata.plugins.registry import get_registry
from borgata.trades.python import PythonTrade
from tests.vetting_fixtures import job, racket


def _cmds(root: Path) -> dict[str, str | None]:
    return {s.name: s.cmd for s in PythonTrade().vetting(racket(root, trade="python"))}


def test_registered_and_satisfies_protocol() -> None:
    trade = get_registry().get("trades", "python")
    assert isinstance(trade, Trade)
    assert trade.name == "python"


def test_bare_repo_gets_no_tools(tmp_path: Path) -> None:
    assert _cmds(tmp_path) == {}


def test_tools_from_tool_tables_with_uv(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='x'\n[tool.ruff]\nline-length=100\n[tool.pyright]\n"
        "[tool.pytest.ini_options]\n"
    )
    (tmp_path / "uv.lock").write_text("")
    assert _cmds(tmp_path) == {
        "ruff_check": "uv run ruff check .",
        "ruff_format": "uv run ruff format --check .",
        "pyright": "uv run pyright",
        "pytest": "uv run pytest -q",
    }


def test_tools_from_declared_dependencies_without_uv(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='x'\ndependencies=['requests>=2']\n"
        "[dependency-groups]\ndev=['Ruff==0.6', {include-group='lint'}]\nlint=[]\n"
    )
    (tmp_path / "requirements-dev.txt").write_text("# tools\npyright\n-r base.txt\n")
    assert _cmds(tmp_path) == {
        "ruff_check": "ruff check .",
        "ruff_format": "ruff format --check .",
        "pyright": "pyright",
    }


def test_pytest_whenever_tests_folder_exists(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    assert _cmds(tmp_path) == {"pytest": "pytest -q"}


def test_broken_pyproject_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("not = [toml")
    assert _cmds(tmp_path) == {}


def test_sitdown_triggers() -> None:
    trade = PythonTrade()
    assert trade.sitdown_triggers(job(), ["src/app.py", "tests/test_app.py"]) == []
    reasons = trade.sitdown_triggers(
        job(), ["pyproject.toml", "requirements-dev.txt", "src/db/migrations/0002_add.py"]
    )
    assert reasons == [
        "dependency declarations changed: pyproject.toml, requirements-dev.txt",
        "migrations changed: src/db/migrations/0002_add.py",
    ]
    assert trade.sitdown_triggers(job(), ["migrations/003_x.sql"]) == [
        "migrations changed: migrations/003_x.sql"
    ]


def test_old_job_sources_and_hints(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    trade = PythonTrade()
    assert trade.old_job_sources(racket(tmp_path)) == ["src/"]
    assert trade.crew_floor(job(), ["src/a.py"]) is None
    assert "sit-down" in trade.contract_hints()
