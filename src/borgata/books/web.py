"""Shared plumbing for the Books routes: settings, per-request DB, templates, redirects."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup

from borgata.config import Settings
from borgata.db.connection import connect

HERE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=HERE / "templates")


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


@contextmanager
def db(request: Request) -> Iterator[sqlite3.Connection]:
    """A fresh connection for this request, closed afterwards (same thread throughout)."""
    conn = connect(settings_of(request).db_path)
    try:
        yield conn
    finally:
        conn.close()


def render(
    request: Request, name: str, context: dict[str, Any], *, status_code: int = 200
) -> HTMLResponse:
    """Render a page or fragment; full pages also get the app shell (sidebar, top bar)."""
    if not name.startswith("_") and "shell" not in context:
        from borgata.books import queries

        with db(request) as conn:
            context = {**context, "shell": queries.shell(conn)}
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def back(url: str) -> RedirectResponse:
    """POST-redirect-GET."""
    return RedirectResponse(url, status_code=303)


def editor_link(settings: Settings, path: Path | str) -> str:
    return settings.books.editor_url.replace("{path}", quote(str(path)))


# --- template filters -------------------------------------------------------------------


def fmt_ts(value: str | None) -> str:
    """A stored UTC time in this machine's local time zone (Don's laptop, D-047):
    2026-09-24T07:00:00.000Z -> 2026-09-24 12:00 AM PDT. Storage stays ISO-8601 UTC."""
    if not value:
        return "–"
    try:
        then = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:16].replace("T", " ")
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    local = then.astimezone()
    hour = local.hour % 12 or 12  # 12-hour clock (Don's choice)
    clock = f"{hour}:{local:%M} {'AM' if local.hour < 12 else 'PM'}"
    return f"{local:%Y-%m-%d} {clock} {local.tzname() or ''}".rstrip()


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def fmt_ms(value: float | None) -> str:
    """A stage time: '820 ms', '4.2 s', '1m 03s'."""
    if value is None:
        return "–"
    if value < 1000:
        return f"{value:.0f} ms"
    if value < 60_000:
        return f"{value / 1000:.1f} s"
    return fmt_duration(value / 1000)


def fmt_usd(value: float | None) -> str:
    return "–" if value is None else f"${value:.2f}"


def fmt_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} MB"


def web_url(value: str | None) -> str:
    """Only http(s) links reach an href; anything else (e.g. javascript:) becomes '#'."""
    return value if value and urlsplit(value).scheme in ("http", "https") else "#"


def fmt_since(value: str | None, now: datetime | None = None) -> str:
    """How long since an ISO-8601 UTC time, compact: '45s', '12m', '1h 5m', '2d 3h'."""
    if not value:
        return ""
    try:
        then = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return ""
    s = max(0, int(((now or datetime.now(UTC)) - then).total_seconds()))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


def _asset_version() -> str:
    """Changes whenever a static file does, so browsers never run stale JS or CSS."""
    static = Path(__file__).parent / "static"
    stamp = max((p.stat().st_mtime_ns for p in static.glob("*") if p.is_file()), default=0)
    return format(stamp, "x")[-10:]


_ENUM = re.compile(r"(?:(?<=\s)|^)\(?(\d{1,2})[).](?=\s)")


def fmt_agent_text(value: str | None) -> Markup:
    """An agent's question or note as readable markdown (D-045): inline enumerations like
    '… (1) Which stack? (2) Which tests?' become a numbered list, then markdown is rendered
    (raw HTML stays escaped)."""
    text = (value or "").strip()
    if "\n" not in text and len(_ENUM.findall(text)) >= 2:
        first = _ENUM.search(text)
        assert first is not None
        lead, rest = text[: first.start()].rstrip(), text[first.start() :]
        items = [i.strip() for i in _ENUM.split(rest)[2::2]]
        nums = _ENUM.findall(rest)
        listed = "\n".join(f"{n}. {item}" for n, item in zip(nums, items, strict=False))
        text = f"{lead}\n\n{listed}" if lead else listed
    return fmt_md(text)


def fmt_md(value: str | None) -> Markup:
    """Agent-written text as markdown; raw HTML stays escaped (html=False)."""
    return Markup(_md.render(value or ""))


_md = MarkdownIt("commonmark", {"html": False, "breaks": True})

templates.env.filters.update(
    ts=fmt_ts,
    duration=fmt_duration,
    ms=fmt_ms,
    usd=fmt_usd,
    bytes=fmt_bytes,
    web_url=web_url,
    md=fmt_md,
    since=fmt_since,
    agent=fmt_agent_text,
)


class _AssetVersion:
    """Rendered as `?v=…`; read on every page so an edited file busts caches without a restart."""

    def __str__(self) -> str:
        return _asset_version()


templates.env.globals["asset_v"] = _AssetVersion()
