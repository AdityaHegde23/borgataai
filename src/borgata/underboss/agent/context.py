"""What an Underboss agent tick is bound to: the family view only (§3.2 isolation)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from borgata import omerta_watch
from borgata.agentshell import Budget
from borgata.config import Settings
from borgata.dossier import NOTEBOOK, UNDERBOSS, create_skeleton, dossier_dir
from borgata.dossier.tools import DossierTools
from borgata.embeddings import OllamaEmbedder
from borgata.plugins.registry import Registry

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
    web_lookups: int = 0
    google_calls: int = 0
    _dossier: DossierTools | None = None
    _notebook: DossierTools | None = None

    @property
    def actor(self) -> str:
        return ACTOR

    def _scan(self, text: str) -> list[object]:
        problem = omerta_watch.check(self.conn, text, actor=ACTOR, where="dossier")
        return [problem] if problem else []

    @property
    def dossier(self) -> DossierTools:
        if self._dossier is None:
            path = dossier_dir(self.settings.dossiers_root, UNDERBOSS)
            create_skeleton(path, created_by=ACTOR)
            cfg = self.settings.old_jobs
            embedder = OllamaEmbedder(cfg.embed_url, cfg.embed_model) if cfg.semantic else None
            self._dossier = DossierTools(
                self.conn, UNDERBOSS, path, self._scan, actor=ACTOR, embedder=embedder
            )
        return self._dossier

    @property
    def notebook(self) -> DossierTools:
        """Jimmy's private notes. The scheduled family tick never asks for this."""
        if self._notebook is None:
            path = dossier_dir(self.settings.dossiers_root, NOTEBOOK)
            create_skeleton(path, created_by=ACTOR)
            self._notebook = DossierTools(
                self.conn, NOTEBOOK, path, self._scan, actor=ACTOR, embedder=None
            )
        return self._notebook
