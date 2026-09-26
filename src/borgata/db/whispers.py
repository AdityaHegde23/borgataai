"""Whispers: wake-up events for the Underboss engine (§7.2)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from borgata.clock import now_iso


def add(
    conn: sqlite3.Connection,
    type_: str,
    *,
    racket_id: str | None = None,
    job_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO whispers (type, racket_id, job_id, payload, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            type_,
            racket_id,
            job_id,
            json.dumps(payload, sort_keys=True) if payload is not None else None,
            now_iso(),
        ),
    )
