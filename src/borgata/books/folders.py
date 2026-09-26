"""The Books' folder picker: list directories under Don's home (read-only, no hidden)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

MAX_ENTRIES = 300


def listing(path: str) -> dict[str, Any]:
    home = Path.home().resolve()
    target = Path(path).expanduser().resolve() if path else home
    if not target.is_relative_to(home) or not target.is_dir():
        target = home
    dirs = []
    try:
        entries = sorted(target.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        entries = []
    for entry in entries:
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        dirs.append({"name": entry.name, "path": str(entry), "is_git": (entry / ".git").exists()})
        if len(dirs) >= MAX_ENTRIES:
            break
    return {
        "path": str(target),
        "parent": str(target.parent) if target != home else None,
        "is_git": (target / ".git").exists(),
        "dirs": dirs,
    }
