"""Shared helpers for the dossier tests."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from borgata.dossier import create_skeleton, dossier_dir

if TYPE_CHECKING:
    from borgata.dossier.tools import DossierTools

NS = "racket:demo"


def no_secrets(text: str) -> Sequence[object]:
    return []


def make_dossier(root: Path, racket_id: str = "demo") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = dossier_dir(root, racket_id)
    create_skeleton(path, created_by="test")
    return path


def tools_for(
    conn: sqlite3.Connection, root: Path, racket_id: str = "demo", scanner=no_secrets
) -> DossierTools:
    from borgata.dossier.tools import DossierTools

    return DossierTools(
        conn,
        f"racket:{racket_id}",
        make_dossier(root, racket_id),
        scanner,
        actor=f"consigliere:{racket_id}",
    )


def hand_page(
    wiki: Path,
    name: str,
    body: str,
    *,
    kind: str = "note",
    summary: str = "a page",
    sources: list[str] | None = None,
    updated: str = "2026-09-01T00:00:00.000Z",
) -> Path:
    """Write a page directly, as Don would by hand (no guards)."""
    meta = {"kind": kind, "summary": summary, "sources": sources or ["hit:h1"], "updated": updated}
    path = wiki / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{yaml.safe_dump(meta, sort_keys=False)}---\n{body}")
    return path


def ledger_actions(conn: sqlite3.Connection) -> list[str]:
    return [r["action"] for r in conn.execute("SELECT action FROM ledger ORDER BY id")]
