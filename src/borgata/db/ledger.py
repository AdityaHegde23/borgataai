"""The ledger: append-only audit log. Every state change writes a row."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from borgata.clock import now_iso


def write(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    *,
    racket_id: str | None = None,
    job_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO ledger (ts, actor, racket_id, job_id, action, detail) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            now_iso(),
            actor,
            racket_id,
            job_id,
            action,
            json.dumps(detail, sort_keys=True) if detail is not None else None,
        ),
    )
