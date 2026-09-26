"""What a Consigliere tick is bound to. Built once per tick, for exactly one racket.

Tools read everything from here and never take a racket id, so an agent can't address
another racket (CLAUDE.md isolation rule).
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from typing import cast

from borgata.config import Settings
from borgata.dossier import racket_namespace
from borgata.dossier.tools import DossierTools
from borgata.models import Racket
from borgata.plugins.protocols import Trade
from borgata.plugins.registry import Registry
from borgata.vetting.omerta import OmertaError, scan_text


@dataclass
class Budget:
    steps: int
    tokens: int
    seconds: float
    used_steps: int = 0
    used_tokens: int = 0
    started: float = field(default_factory=time.monotonic)

    def exhausted(self) -> str | None:
        if self.used_steps >= self.steps:
            return f"step budget ({self.steps}) used up"
        if self.used_tokens >= self.tokens:
            return f"token budget ({self.tokens}) used up"
        if time.monotonic() - self.started >= self.seconds:
            return f"time budget ({self.seconds:.0f}s) used up"
        return None


@dataclass
class TickContext:
    conn: sqlite3.Connection
    settings: Settings
    registry: Registry
    racket: Racket
    hit_id: str  # this tick's own hit row (role consigliere)
    budget: Budget
    jobs_created: int = 0
    current_call_id: str = ""
    fallback: bool = False
    _dossier: DossierTools | None = None

    @property
    def actor(self) -> str:
        return f"consigliere:{self.racket.id}"

    @property
    def trade(self) -> Trade:
        return cast(Trade, self.registry.get("trades", self.racket.trade))

    @property
    def dossier(self) -> DossierTools:
        if self._dossier is None:
            self._dossier = DossierTools(
                self.conn,
                racket_namespace(self.racket.id),
                self.racket.dossier_path,
                omerta_scanner,
                actor=self.actor,
            )
        return self._dossier


def omerta_scanner(text: str) -> list[object]:
    """Scanner for dossier writes: findings refuse the write; an unusable scanner too."""
    try:
        return list(scan_text(text))
    except OmertaError as exc:
        return [f"omerta unavailable: {exc}"]
