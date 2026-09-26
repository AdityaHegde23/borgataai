"""Plain SQL migrations: migrations/NNN_name.sql, tracked in PRAGMA user_version."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from borgata.clock import now_iso

_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    path: Path


def discover(migrations_dir: Path) -> list[Migration]:
    found: dict[int, Migration] = {}
    for path in sorted(migrations_dir.glob("*.sql")):
        match = _NAME.match(path.name)
        if match is None:
            raise MigrationError(f"bad migration file name: {path.name} (want NNN_name.sql)")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(f"duplicate migration version {version:03d}")
        found[version] = Migration(version, path)
    versions = sorted(found)
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migration versions must be contiguous from 001, got {versions}")
    return [found[v] for v in versions]


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection, migrations_dir: Path) -> list[int]:
    """Apply pending migrations, each in its own transaction. Returns applied versions."""
    migrations = discover(migrations_dir)
    current = current_version(conn)
    if current > len(migrations):
        raise MigrationError(f"database is at version {current}, newer than the migrations")
    applied: list[int] = []
    for m in migrations[current:]:
        _apply(conn, m)
        applied.append(m.version)
    return applied


def _apply(conn: sqlite3.Connection, m: Migration) -> None:
    sql = m.path.read_text()
    # executescript would COMMIT on its own; wrap it so the schema, user_version and the
    # ledger row land together or not at all.
    script = (
        f"BEGIN IMMEDIATE;\n{sql}\n;PRAGMA user_version = {m.version};\n"
        "INSERT INTO ledger (ts, actor, action, detail) VALUES "
        f"('{now_iso()}', 'don', 'db_migrate', "
        f"'{{\"version\": {m.version}}}');\nCOMMIT;"
    )
    try:
        conn.executescript(script)
    except sqlite3.Error as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise MigrationError(f"migration {m.path.name} failed: {exc}") from exc
