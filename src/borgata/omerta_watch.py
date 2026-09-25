"""Omertà for text, with the P1 hook: a secret found in anything written (contract, dossier,
kick-up, order, PR text, Books upload) is refused AND ledgered as `omerta_finding`, which
the engine's P1 rules turn into an immediate P1 (§8.6). The value is never recorded.
"""

from __future__ import annotations

import sqlite3

from borgata.db import ledger
from borgata.db.tx import transaction
from borgata.vetting.omerta import OmertaError, scan_text


def check(
    conn: sqlite3.Connection, text: str, *, actor: str, where: str, racket_id: str | None = None
) -> str | None:
    """None if clean; otherwise why it's refused. Findings raise a P1; an unusable scanner
    only refuses (fail closed)."""
    try:
        findings = scan_text(text)
    except OmertaError as exc:
        return f"the Omertà secret scan couldn't run ({exc})"
    if not findings:
        return None
    rules = sorted({f.rule_id for f in findings})
    with transaction(conn):
        ledger.write(
            conn,
            actor,
            "omerta_finding",
            racket_id=racket_id,
            detail={"where": where, "rules": rules},
        )
    return f"it failed the Omertà secret scan ({', '.join(rules)})"
