"""What an Underboss agent tick is bound to: the family view only (§3.2 isolation)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from borgata.agentshell import Budget
from borgata.config import Settings
from borgata.dossier import UNDERBOSS, create_skeleton, dossier_dir
from borgata.dossier.tools import DossierTools
from borgata.embeddings import OllamaEmbedder
from borgata.plugins.registry import Registry
from borgata.vetting.omerta import OmertaError, scan_text

ACTOR = "underboss_agent"


@dataclass
class UnderbossContext:
    conn: sqlite3.Connection
    settings: Settings
    registry: Registry
    hit_id: str
    budget: Budget
    current_call_id: str = ""
    fallback: bool = False
    _dossier: DossierTools | None = None

    @property
    def actor(self) -> str:
        return ACTOR

    @property
    def dossier(self) -> DossierTools:
        if self._dossier is None:
            path = dossier_dir(self.settings.dossiers_root, UNDERBOSS)
            create_skeleton(path, created_by=ACTOR)
            cfg = self.settings.old_jobs
            embedder = OllamaEmbedder(cfg.embed_url, cfg.embed_model) if cfg.semantic else None
            self._dossier = DossierTools(
                self.conn, UNDERBOSS, path, _scanner, actor=ACTOR, embedder=embedder
            )
        return self._dossier


def _scanner(text: str) -> list[object]:
    try:
        return list(scan_text(text))
    except OmertaError as exc:
        return [f"omerta unavailable: {exc}"]
