"""Dossier namespaces: 'racket:<id>' for a racket, 'underboss' for the Underboss (§7.4).

The namespace keys every derived-index row and structured fact. The folder on disk is
`<racket>/.borgata/dossier/` or `<dossiers_root>/underboss/`.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext

from borgata.db.tx import transaction

UNDERBOSS = "underboss"
NOTEBOOK = "notebook"

_RACKET = re.compile(r"^racket:([a-z0-9][a-z0-9-]{0,63})$")

Scanner = Callable[[str], Sequence[object]]
"""Omertà hook: text -> findings. Any finding refuses the write."""


class DossierError(ValueError):
    """A dossier call was refused. The message is safe to show the calling agent."""


def racket_namespace(racket_id: str) -> str:
    namespace = f"racket:{racket_id}"
    check_namespace(namespace)
    return namespace


def check_namespace(namespace: str) -> str:
    if namespace not in (UNDERBOSS, NOTEBOOK) and _RACKET.match(namespace) is None:
        raise DossierError(f"bad dossier namespace: {namespace!r}")
    return namespace


def racket_id_of(namespace: str) -> str | None:
    """The racket id for 'racket:<id>', None for 'underboss' and 'notebook'."""
    match = _RACKET.match(check_namespace(namespace))
    return match.group(1) if match else None


def folder_name(namespace: str) -> str:
    """The dossier folder name under dossiers_root for this namespace."""
    return racket_id_of(namespace) or namespace


def lint_family_key(namespace: str) -> str:
    """The `family` key holding the latest lint findings, read by the Books."""
    return f"dossier_lint:{folder_name(namespace)}"


@contextmanager
def ensure_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Join the caller's transaction if one is open, else run in a new one."""
    ctx = nullcontext(conn) if conn.in_transaction else transaction(conn)
    with ctx:
        yield conn


def scan(scanner: Scanner, text: str, what: str) -> None:
    """Run Omertà on text; refuse without echoing the findings (they may hold the secret)."""
    findings = list(scanner(text))
    if findings:
        raise DossierError(
            f"Omertà: {len(findings)} possible secret(s) in {what}; remove them and retry"
        )
