"""Repository for the `rackets` table. Callers own the transaction and the ledger row."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from borgata.clock import now_iso
from borgata.manifest import Manifest
from borgata.models import Racket, RacketStatus


def insert_from_manifest(
    conn: sqlite3.Connection, m: Manifest, racket_path: Path, dossier_path: Path
) -> None:
    """Register a racket from its manifest. Always unblessed, whatever the manifest says."""
    now = now_iso()
    conn.execute(
        """
        INSERT INTO rackets (
          id, name, trade, front, description, blessed, priority, crew, consigliere_crew,
          allow_escalation, deadline, racket_path, context_path, rules_path, dossier_path,
          associates, settings, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            m.id,
            m.name,
            m.trade,
            m.front,
            m.description,
            m.priority,
            m.crew,
            m.consigliere_crew,
            int(m.allow_escalation),
            m.deadline.isoformat() if m.deadline else None,
            str(racket_path),
            m.paths.context,
            m.paths.rules,
            str(dossier_path),
            json.dumps(m.associates),
            json.dumps(m.settings_json(), sort_keys=True),
            now,
            now,
        ),
    )


def get(conn: sqlite3.Connection, racket_id: str) -> Racket | None:
    row = conn.execute("SELECT * FROM rackets WHERE id = ?", (racket_id,)).fetchone()
    return Racket.from_row(row) if row else None


def list_all(conn: sqlite3.Connection) -> list[Racket]:
    rows = conn.execute("SELECT * FROM rackets ORDER BY priority, id").fetchall()
    return [Racket.from_row(r) for r in rows]


def set_blessed(conn: sqlite3.Connection, racket_id: str, blessed: bool) -> bool:
    cur = conn.execute(
        "UPDATE rackets SET blessed = ?, updated_at = ? WHERE id = ?",
        (int(blessed), now_iso(), racket_id),
    )
    return cur.rowcount == 1


def touch_progress(conn: sqlite3.Connection, racket_id: str) -> None:
    now = now_iso()
    conn.execute(
        "UPDATE rackets SET last_progress_at = ?, updated_at = ? WHERE id = ?",
        (now, now, racket_id),
    )


def set_status(conn: sqlite3.Connection, racket_id: str, status: RacketStatus) -> bool:
    cur = conn.execute(
        "UPDATE rackets SET status = ?, updated_at = ? WHERE id = ?",
        (status, now_iso(), racket_id),
    )
    return cur.rowcount == 1
