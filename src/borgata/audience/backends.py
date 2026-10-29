"""Which ear, mouth and brain Jimmy uses. Config is the default; the Jimmy tab overrides it."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from borgata.config import Settings
from borgata.db import family, ledger
from borgata.db.tx import transaction

EARS = ("parakeet", "lfm")
MOUTHS = ("kokoro", "lfm")
# qwen: Qwen answers everything. lfm: LFM takes small talk, Qwen the rest (a code rule).
# lfm_only: LFM answers everything it can, and hands off only when it calls ask_jimmy.
BRAINS = ("qwen", "lfm", "lfm_only")
KEYS = {"ear": "jimmy_ear", "mouth": "jimmy_mouth", "brain": "jimmy_brain"}
THINK = "jimmy_think"


class BackendError(ValueError):
    """Not one of the known backends."""


@dataclass(frozen=True)
class Backends:
    ear: str
    mouth: str
    brain: str


def chosen(conn: sqlite3.Connection, settings: Settings) -> Backends:
    cfg = settings.audience
    return Backends(
        ear=_pick(family.get(conn, KEYS["ear"]), EARS, cfg.ear),
        mouth=_pick(family.get(conn, KEYS["mouth"]), MOUTHS, cfg.mouth),
        brain=_pick(family.get(conn, KEYS["brain"]), BRAINS, cfg.brain),
    )


def thinks(conn: sqlite3.Connection, settings: Settings) -> bool:
    """Whether Qwen thinks before it answers Don. Off is much faster; on is more careful."""
    value = family.get(conn, THINK)
    if value in ("0", "1"):
        return value == "1"
    return bool(settings.crews.local.underboss_think)


def choose(
    conn: sqlite3.Connection, *, ear: str, mouth: str, brain: str, think: bool | None = None
) -> None:
    """Don's choice from the Books. The ear picks it up on its next pass."""
    if ear not in EARS or mouth not in MOUTHS or brain not in BRAINS:
        raise BackendError("unknown ear, mouth or brain")
    detail: dict[str, object] = {"ear": ear, "mouth": mouth, "brain": brain}
    with transaction(conn):
        for key, value in (("ear", ear), ("mouth", mouth), ("brain", brain)):
            family.put(conn, KEYS[key], value)
        if think is not None:
            family.put(conn, THINK, "1" if think else "0")
            detail["think"] = think
        ledger.write(conn, "don", "jimmy_backends", detail=detail)


def _pick(value: str | None, allowed: tuple[str, ...], default: str) -> str:
    return value if value in allowed else default
