"""What a Consigliere tick is bound to. Built once per tick, for exactly one racket.

Tools read everything from here and never take a racket id, so an agent can't address
another racket (CLAUDE.md isolation rule).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import cast

from borgata import omerta_watch
from borgata.agentshell import Budget
from borgata.config import Settings
from borgata.dossier import racket_namespace
from borgata.dossier.tools import DossierTools
from borgata.embeddings import Embedder, OllamaEmbedder
from borgata.models import Racket
from borgata.plugins.protocols import Trade
from borgata.plugins.registry import Registry
from borgata.vetting.omerta import OmertaError, scan_text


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
    no_pause: bool = False  # on Claude Code nothing can wait mid-session (D-049)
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
                self._scan,
                actor=self.actor,
                embedder=dossier_embedder(self.settings),
            )
        return self._dossier

    def _scan(self, text: str) -> list[object]:
        """Dossier writes: findings refuse the write and raise a P1 (ledger `omerta_finding`)."""
        problem = omerta_watch.check(
            self.conn, text, actor=self.actor, where="dossier", racket_id=self.racket.id
        )
        return [problem] if problem else []


def dossier_embedder(settings: Settings) -> Embedder | None:
    """The local embedder for hybrid dossier search, or None when semantic search is off."""
    cfg = settings.old_jobs
    return OllamaEmbedder(cfg.embed_url, cfg.embed_model) if cfg.semantic else None


def omerta_scanner(text: str) -> list[object]:
    """Scanner for dossier writes: findings refuse the write; an unusable scanner too."""
    try:
        return list(scan_text(text))
    except OmertaError as exc:
        return [f"omerta unavailable: {exc}"]
