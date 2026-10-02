"""Dossier folders on disk (docs/PROJECT.md §7.4).

A racket's dossier is `<racket>/.borgata/dossier/`; the Underboss's is `<dossiers_root>/underboss/`:

    raw/          sources Don drops in (business docs, specs); agents never edit them
    wiki/         pages the Consigliere keeps; index.md is the catalog, log.md is append-only

Creating the skeleton is deterministic. Filling the wiki is the Consigliere's job, through
the guarded tools in `borgata.dossier.tools`.
"""

from __future__ import annotations

from pathlib import Path

from borgata.clock import now_iso
from borgata.dossier.namespace import UNDERBOSS

__all__ = ["UNDERBOSS", "create_skeleton", "dossier_dir"]

RAW_README = """# Raw sources

Drop business documents, specs, notes and anything else the family should know about
this racket here. Agents read these files but never edit them. The Consigliere compiles
them into the wiki next door.
"""

INDEX_SEED = """# Index

<!-- One line per wiki page: - [[page]] — what it covers. Kept by the Consigliere. -->
"""


def dossier_dir(dossiers_root: Path, namespace: str) -> Path:
    path = (dossiers_root / namespace).resolve()
    if path.parent != dossiers_root.resolve():
        raise ValueError(f"bad dossier namespace: {namespace!r}")
    return path


def create_skeleton(path: Path, *, created_by: str) -> None:
    """Create raw/ and wiki/ with a seed index and log. Never overwrites existing files."""
    (path / "raw").mkdir(parents=True, exist_ok=True)
    (path / "wiki").mkdir(parents=True, exist_ok=True)
    _write_once(path / "raw" / "README.md", RAW_README)
    _write_once(path / "wiki" / "index.md", INDEX_SEED)
    _write_once(path / "wiki" / "log.md", f"# Log\n\n- {now_iso()} created by {created_by}\n")


def _write_once(path: Path, text: str) -> None:
    if not path.exists():
        path.write_text(text)
