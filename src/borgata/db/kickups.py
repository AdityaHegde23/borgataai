"""Kick-ups: short reports up to the Underboss (§7.2). No secrets, no sit-down details."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Literal

from borgata.clock import now_iso

KickupKind = Literal["progress", "blocked", "sitdown_required", "done", "risk", "daily"]
Urgency = Literal["low", "normal", "high"]
SUMMARY_CAP = 500


def add(
    conn: sqlite3.Connection,
    racket_id: str,
    kind: KickupKind,
    summary: str,
    *,
    urgency: Urgency = "normal",
    metrics: dict[str, Any] | None = None,
) -> str:
    kickup_id = "k-" + uuid.uuid4().hex[:10]
    conn.execute(
        "INSERT INTO kickups (id, racket_id, kind, urgency, summary, metrics, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            kickup_id,
            racket_id,
            kind,
            urgency,
            summary[:SUMMARY_CAP],
            json.dumps(metrics, sort_keys=True) if metrics is not None else None,
            now_iso(),
        ),
    )
    return kickup_id
