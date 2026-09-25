"""Structured facts: small machine-read state in the `dossier` table (§7.4).

Keyed by (namespace, key), value JSON: current focus, known blockers, recent decision ids.
Writes are Omertà-scanned, size-capped and ledgered.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from borgata.clock import now_iso
from borgata.db import ledger
from borgata.dossier.namespace import (
    DossierError,
    Scanner,
    check_namespace,
    ensure_tx,
    racket_id_of,
    scan,
)

FACT_MAX_CHARS = 4_000

_KEY = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")


def is_key(key: str) -> bool:
    return _KEY.match(key) is not None


def check_key(key: str) -> str:
    if not is_key(key):
        raise DossierError(f"bad fact key {key!r}: lowercase letters, digits, _ . : - (max 64)")
    return key


def read_fact(conn: sqlite3.Connection, namespace: str, key: str) -> Any | None:
    """The fact's value, or None if unset."""
    check_namespace(namespace)
    row = conn.execute(
        "SELECT value FROM dossier WHERE namespace = ? AND key = ?", (namespace, check_key(key))
    ).fetchone()
    return json.loads(row["value"]) if row else None


def read_facts(conn: sqlite3.Connection, namespace: str) -> dict[str, Any]:
    """Every fact in the namespace, by key."""
    check_namespace(namespace)
    rows = conn.execute(
        "SELECT key, value FROM dossier WHERE namespace = ? ORDER BY key", (namespace,)
    )
    return {r["key"]: json.loads(r["value"]) for r in rows}


def set_fact(
    conn: sqlite3.Connection,
    namespace: str,
    key: str,
    value: Any,
    *,
    scanner: Scanner,
    actor: str,
) -> None:
    """Set (or, with value None, delete) a fact."""
    check_namespace(namespace)
    check_key(key)
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise DossierError(f"fact {key!r} must be JSON: {exc}") from exc
    if len(encoded) > FACT_MAX_CHARS:
        raise DossierError(f"fact {key!r} is too big; keep it under {FACT_MAX_CHARS} characters")
    scan(scanner, f"{key}\n{encoded}", f"fact {key!r}")
    with ensure_tx(conn):
        if value is None:
            conn.execute("DELETE FROM dossier WHERE namespace = ? AND key = ?", (namespace, key))
        else:
            conn.execute(
                "INSERT INTO dossier (namespace, key, value, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (namespace, key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (namespace, key, encoded, now_iso()),
            )
        ledger.write(
            conn,
            actor,
            "dossier_fact_cleared" if value is None else "dossier_fact_set",
            racket_id=racket_id_of(namespace),
            detail={"namespace": namespace, "key": key},
        )
