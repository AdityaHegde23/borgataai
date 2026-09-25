from __future__ import annotations

import sqlite3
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
    """Keep the developer's shell (RACKETS_ROOT, BORGATA_*) out of the tests."""
    import os

    for key in list(os.environ):
        if key == "RACKETS_ROOT" or key.startswith("BORGATA_"):
            monkeypatch.delenv(key)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(tmp_path / "data" / "borgata.db")
    migrate(conn, MIGRATIONS)
    yield conn
    conn.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path, migrations_dir=MIGRATIONS, rackets_root=tmp_path / "rackets")


MINIMAL: dict[str, object] = {
    "id": "demo",
    "name": "Demo",
    "trade": "generic",
    "front": "github",
    "git": {"base_branch": "main"},
}

MakeRacket = Callable[..., Path]


@pytest.fixture
def make_racket(tmp_path: Path) -> MakeRacket:
    """Create `<tmp>/rackets/<folder>/.borgata/racket.yaml` from overrides of MINIMAL."""

    def _make(folder: str = "demo", raw: str | None = None, **overrides: object) -> Path:
        path = tmp_path / "rackets" / folder
        (path / ".borgata").mkdir(parents=True, exist_ok=True)
        data = {**MINIMAL, "id": folder, **overrides}
        text = raw if raw is not None else yaml.safe_dump(data)
        (path / ".borgata" / "racket.yaml").write_text(text)
        return path

    return _make
