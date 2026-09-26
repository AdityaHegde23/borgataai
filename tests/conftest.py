from __future__ import annotations

import os
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml

from borgata.config import Settings
from borgata.db.connection import connect
from borgata.db.migrate import migrate

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO_ROOT / "migrations"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell (BORGATA_*) out of the tests."""
    for key in list(os.environ):
        if key.startswith("BORGATA_"):
            monkeypatch.delenv(key)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(tmp_path / "data" / "borgata.db")
    migrate(conn, MIGRATIONS)
    yield conn
    conn.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path, migrations_dir=MIGRATIONS)


MINIMAL: dict[str, object] = {
    "id": "demo",
    "name": "Demo",
    "trade": "generic",
    "front": "github",
    "git": {"base_branch": "main"},
}

MakeRepo = Callable[..., Path]


@pytest.fixture
def make_repo(tmp_path: Path) -> MakeRepo:
    """Create a throwaway git repo `<tmp>/repos/<name>`, optionally with a remote/manifest."""

    def _make(
        name: str = "demo",
        *,
        remote: str | None = "https://github.com/someone/demo.git",
        manifest: dict[str, object] | None = None,
        raw_manifest: str | None = None,
    ) -> Path:
        path = tmp_path / "repos" / name
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
        if remote:
            subprocess.run(["git", "-C", str(path), "remote", "add", "origin", remote], check=True)
        if manifest is not None or raw_manifest is not None:
            (path / ".borgata").mkdir()
            text = raw_manifest if raw_manifest is not None else yaml.safe_dump(manifest)
            (path / ".borgata" / "racket.yaml").write_text(text)
        return path

    return _make
