"""The dossier: a racket's knowledge base, kept as an LLM wiki (docs/PROJECT.md §7.4).

Markdown under `<dossier>/wiki/` is the source of truth; SQLite holds a derived index
(pages, links, FTS5, optional page vectors) that can be rebuilt from the files at any time.
Agents reach it only through `borgata.dossier.tools.DossierTools`, bound to one namespace at
construction.

Modules: `skeleton` (folders on disk), `pages` (parsing), `index` (derived SQLite index),
`vectors` (page embeddings), `search` (BM25 or hybrid, and link walks), `write` (guarded
page writes), `facts` (structured facts),
`lint` (code-only checks), `raw` (Don's sources as text), `tools` (the bound facade).
"""

from __future__ import annotations

from borgata.dossier.namespace import (
    NOTEBOOK,
    UNDERBOSS,
    DossierError,
    lint_family_key,
    racket_id_of,
    racket_namespace,
)
from borgata.dossier.skeleton import create_skeleton, dossier_dir

__all__ = [
    "NOTEBOOK",
    "UNDERBOSS",
    "DossierError",
    "create_skeleton",
    "dossier_dir",
    "lint_family_key",
    "racket_id_of",
    "racket_namespace",
]
