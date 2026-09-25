"""The `web` trade: package.json scripts, package manager, sit-down triggers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from borgata.plugins.protocols import Trade
from borgata.plugins.registry import get_registry
from borgata.trades.web import WebTrade
from tests.vetting_fixtures import job, racket


def _package(root: Path, scripts: dict[str, str]) -> None:
    (root / "package.json").write_text(json.dumps({"name": "x", "scripts": scripts}))


def _cmds(root: Path) -> list[tuple[str, str | None]]:
    return [(s.name, s.cmd) for s in WebTrade().vetting(racket(root, trade="web"))]


def test_registered_and_satisfies_protocol() -> None:
    trade = get_registry().get("trades", "web")
    assert isinstance(trade, Trade)
    assert trade.name == "web"


def test_no_package_json_means_no_steps(tmp_path: Path) -> None:
    assert _cmds(tmp_path) == []


def test_only_existing_scripts_in_a_fixed_order_with_npm(tmp_path: Path) -> None:
    _package(tmp_path, {"build": "vite build", "dev": "vite", "lint": "eslint ."})
    assert _cmds(tmp_path) == [
        ("lint", "CI=true npm run lint"),
        ("build", "CI=true npm run build"),
    ]


@pytest.mark.parametrize(
    ("lockfile", "install", "runner"),
    [
        ("package-lock.json", "npm ci", "npm"),
        ("pnpm-lock.yaml", "pnpm install --frozen-lockfile", "pnpm"),
        ("yarn.lock", "yarn install --frozen-lockfile", "yarn"),
    ],
)
def test_lockfile_picks_the_package_manager(
    tmp_path: Path, lockfile: str, install: str, runner: str
) -> None:
    _package(tmp_path, {"test": "vitest", "typecheck": "tsc --noEmit"})
    (tmp_path / lockfile).write_text("")
    assert _cmds(tmp_path) == [
        ("install", install),
        ("typecheck", f"CI=true {runner} run typecheck"),
        ("test", f"CI=true {runner} run test"),
    ]


def test_sitdown_triggers() -> None:
    trade = WebTrade()
    assert trade.sitdown_triggers(job(), ["src/App.tsx"]) == []
    assert trade.sitdown_triggers(job(), ["src/App.tsx", "package.json", "pnpm-lock.yaml"]) == [
        "dependency declarations changed: package.json, pnpm-lock.yaml"
    ]
    assert trade.sitdown_triggers(job(), ["packages/ui/package.json"]) != []


def test_old_job_sources_and_hints(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "components").mkdir()
    trade = WebTrade()
    assert trade.old_job_sources(racket(tmp_path)) == ["src/", "components/"]
    assert trade.crew_floor(job(), []) is None
    assert "sit-down" in trade.contract_hints()
