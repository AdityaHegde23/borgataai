"""Family state (the `family` table) as the Books read and write it (§7.2, D-004).

Keys the Books use:
    lying_low               '1' | '0'            global pause (§9)
    bank                    'open' | 'closed'    the Bank switch (D-004); absent means open
    morning_word            JSON {"text", "at"}  written by the Underboss agent (§8.8)
    audience_muted          '1' | '0'            Jimmy's mic (§8.10); absent means listening
    audience_ear            JSON {"phase","at"}  what the ear is doing right now; not a ledger row
    dossier_lint:<racket>   JSON list            last lint findings for a racket's dossier
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

LYING_LOW = "lying_low"
BANK = "bank"
MORNING_WORD = "morning_word"
AUDIENCE_MUTED = "audience_muted"
AUDIENCE_EAR = "audience_ear"


def lint_key(racket_id: str) -> str:
    return f"dossier_lint:{racket_id}"


def get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM family WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def get_json(conn: sqlite3.Connection, key: str) -> Any:
    """The key's value parsed as JSON, or None if absent or not valid JSON."""
    value = get(conn, key)
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def put(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO family (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def lying_low(conn: sqlite3.Connection) -> bool:
    return get(conn, LYING_LOW) == "1"


def audience_muted(conn: sqlite3.Connection) -> bool:
    return get(conn, AUDIENCE_MUTED) == "1"


def bank_open(conn: sqlite3.Connection) -> bool:
    return get(conn, BANK) != "closed"
