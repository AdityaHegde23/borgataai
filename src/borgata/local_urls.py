"""URLs for local reviews (the `local` front): `local://<repo>?base=<branch>#<job branch>`.

Core helpers so the Books and the front plugin share them without the core importing a
plugin module.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit


def local_url(repo: Path, branch: str, base: str) -> str:
    return f"local://{quote(str(repo))}?base={quote(base)}#{quote(branch)}"


def parse_local_url(url: str) -> tuple[Path, str, str]:
    parts = urlsplit(url)
    base = parse_qs(parts.query).get("base", ["main"])[0]
    return Path(unquote(parts.netloc + parts.path)), unquote(parts.fragment), base
