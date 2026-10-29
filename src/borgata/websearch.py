"""A live web lookup. The query leaves this machine.

Jimmy calls this only when Don asked something the family and the notebook
cannot answer (the weather, the news). Both crews use this function: the local
model and Claude Code see the same tool.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
import tempfile
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

TIMEOUT_S = 8
READ_CAP = 4000
MAX_DOWNLOAD = 400_000
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class WebSearchError(RuntimeError):
    """The lookup failed. The model should say it does not know."""


def search(query: str, *, limit: int = 5) -> list[dict[str, str]]:
    """Titles, urls and snippets from Google, then any other engine that answers.

    `verify=False` is this machine: its TLS intercept is not in the trust store
    ddgs uses, so a verified call comes back empty. curl (the page reader) uses
    the system store and does check certificates.
    """
    try:
        from ddgs import DDGS
    except ImportError as exc:
        raise WebSearchError("web search is not installed (pip install ddgs)") from exc
    client = DDGS(timeout=TIMEOUT_S, verify=False)
    try:
        raw = _query(client, query, limit, "google") or _query(client, query, limit, "auto")
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    out: list[dict[str, str]] = []
    for row in raw[:limit]:
        if not isinstance(row, dict):
            continue
        out.append(
            {
                "title": str(row.get("title") or "")[:200],
                "url": str(row.get("href") or ""),
                "snippet": str(row.get("body") or "")[:400],
            }
        )
    return out


def _query(client: object, query: str, limit: int, backend: str) -> list[object]:
    try:
        found = client.text(query, max_results=limit, backend=backend)  # type: ignore[attr-defined]
    except Exception:
        return []
    return list(found or [])


def require_public_https(url: str, *, resolve: Callable[..., list] | None = None) -> str:
    """Refuse anything that is not a public https site. Returns the host."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise WebSearchError("only public https pages")
    if parsed.port not in (None, 443) or host.lower() in {"localhost"} or host.endswith(".local"):
        raise WebSearchError("that address stays on this machine")
    lookup = resolve or socket.getaddrinfo
    try:
        infos = lookup(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise WebSearchError("that page didn't resolve") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise WebSearchError("that address stays on this machine")
    return host


def read_url(url: str, *, limit: int = READ_CAP) -> str:
    """The readable text of one public page, capped. The final URL is checked again.

    curl uses the system trust store. Python's client rejects this machine's
    certificate and the page comes back empty.
    """
    require_public_https(url)
    fd, name = tempfile.mkstemp(suffix=".html")
    os.close(fd)
    path = Path(name)
    try:
        proc = subprocess.run(
            [
                "curl",
                "-fsS",
                "-L",
                "--max-redirs",
                "3",
                "--max-time",
                str(TIMEOUT_S),
                "--max-filesize",
                str(MAX_DOWNLOAD),
                "-A",
                _UA,
                "-o",
                str(path),
                "-w",
                "%{url_effective}",
                url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise WebSearchError("that page didn't load")
        require_public_https(proc.stdout.strip())
        raw = path.read_bytes()
    except WebSearchError:
        raise
    except OSError as exc:
        raise WebSearchError("that page didn't load") from exc
    finally:
        path.unlink(missing_ok=True)
    text = _html_text(raw.decode("utf-8", errors="replace"))
    if not text:
        raise WebSearchError("that page had no text")
    return text[:limit]


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _html_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line)
