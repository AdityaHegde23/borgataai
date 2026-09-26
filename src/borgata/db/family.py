"""Family state: global key/value (lying_low, bank, bank_usage, underboss_heartbeat, ...)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM family WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def get_json(conn: sqlite3.Connection, key: str) -> Any:
    raw = get(conn, key)
    return json.loads(raw) if raw else None


def put(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO family (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def put_json(conn: sqlite3.Connection, key: str, value: Any) -> None:
    put(conn, key, json.dumps(value, sort_keys=True))


def delete(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM family WHERE key = ?", (key,))


def lying_low(conn: sqlite3.Connection) -> bool:
    return get(conn, "lying_low") in ("1", "true")
