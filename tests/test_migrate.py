from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from borgata.db.connection import connect
from borgata.db.migrate import MigrationError, current_version, discover, migrate
from tests.conftest import MIGRATIONS

TABLES = {
    "rackets",
    "jobs",
    "hits",
    "kickups",
    "sitdowns",
    "whispers",
    "ledger",
    "wires",
    "family",
}


def test_migrate_creates_family_tables_in_wal_mode(tmp_path: Path) -> None:
    conn = connect(tmp_path / "b.db")
    latest = len(discover(MIGRATIONS))
    assert migrate(conn, MIGRATIONS) == list(range(1, latest + 1))
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not {n for n in names if n.startswith(("dossier", "old_job"))}  # D-037: per dossier
    assert names >= TABLES
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert current_version(conn) == latest
    row = conn.execute("SELECT actor, action, ts FROM ledger ORDER BY id").fetchone()
    assert (row["actor"], row["action"]) == ("don", "db_migrate")
    assert row["ts"].endswith("Z")


def test_migrate_is_idempotent(db: sqlite3.Connection) -> None:
    assert migrate(db, MIGRATIONS) == []


def test_failed_migration_rolls_back(tmp_path: Path) -> None:
    mig = tmp_path / "migrations"
    mig.mkdir()
    (mig / "001_init.sql").write_text((MIGRATIONS / "001_init.sql").read_text())
    (mig / "002_broken.sql").write_text("CREATE TABLE extra (id INTEGER);\nNOT VALID SQL;\n")
    conn = connect(tmp_path / "b.db")
    with pytest.raises(MigrationError, match="002_broken"):
        migrate(conn, mig)
    assert current_version(conn) == 1
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'extra'").fetchone() is None


@pytest.mark.parametrize(
    "names", [["001_a.sql", "003_b.sql"], ["1_a.sql"], ["001_a.sql", "001_b.sql"]]
)
def test_bad_migration_sets_are_rejected(tmp_path: Path, names: list[str]) -> None:
    for n in names:
        (tmp_path / n).write_text("SELECT 1;")
    with pytest.raises(MigrationError):
        migrate(connect(tmp_path / "b.db"), tmp_path)
