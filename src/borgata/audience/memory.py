"""Jimmy's memory, read side. Fast in the day; the nightly digest does the writing.

Three layers, cheapest first:
- the session: today's exchanges, straight from the questions table;
- what he knows: the profile pages the digest keeps in the notebook;
- the memory book: Cognee's graph of every past day, read by `recall`.

Nothing here writes during a conversation. The engine never imports this module.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import structlog

from borgata import observe
from borgata.config import Settings

log = structlog.get_logger(__name__)

DATASET = "jimmy"
PAGES = {
    "character": "jimmy/character",
    "morning": "jimmy/morning",
    "profile": "jimmy/profile",
    "people": "jimmy/people",
    "ongoing": "jimmy/ongoing",
}
KNOWN_CAP = 3500
SESSION_CAP = 2500


def session(conn: sqlite3.Connection, now: datetime | None = None, *, skip_id: str = "") -> str:
    """Today's exchanges (local day), oldest first: the short-term memory."""
    local_now = (now or datetime.now(UTC)).astimezone()
    start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    rows = conn.execute(
        "SELECT id, question, spoken, answer, answered_at FROM questions "
        "WHERE channel = 'audience' AND status = 'answered' AND answered_at >= ? AND id != ? "
        "ORDER BY answered_at",
        (start.strftime("%Y-%m-%dT%H:%M:%S"), skip_id),
    ).fetchall()
    lines = [_session_line(row) for row in rows]
    text = "\n".join(lines)
    while len(text) > SESSION_CAP and len(lines) > 1:
        lines.pop(0)
        text = "(earlier today trimmed)\n" + "\n".join(lines)
    return text


def known(read: Callable[[str], str | None]) -> str:
    """What the digest wrote about Don, character first. `read` returns a page or None."""
    parts = []
    for key in ("character", "profile", "people", "ongoing"):
        page = read(PAGES[key])
        if page and page.strip():
            parts.append(_body(page))
    return "\n\n".join(parts)[:KNOWN_CAP]


def recent(conn: sqlite3.Connection, n: int = 2) -> str:
    """The last few turns, oldest first. A follow-up ("how come?") is about these."""
    rows = conn.execute(
        "SELECT question, spoken, answer FROM questions WHERE channel = 'audience' "
        "AND status = 'answered' ORDER BY answered_at DESC LIMIT ?",
        (n,),
    ).fetchall()
    lines = []
    for row in reversed(rows):
        said = " ".join(str(row["spoken"] or row["answer"] or "").split())
        if len(said) > 400:
            said = said[:399].rsplit(" ", 1)[0] + "…"
        lines.append(f"Don: {row['question']}\nYou: {said}")
    return "\n".join(lines)


def on_hand(conn: sqlite3.Connection, settings: Settings) -> str:
    """The short brief LFM gets when it answers alone: no family state, only Jimmy's own memory."""
    from borgata import place
    from borgata.dossier import NOTEBOOK, DossierError, dossier_dir
    from borgata.dossier.search import read_page

    wiki = dossier_dir(settings.dossiers_root, NOTEBOOK) / "wiki"

    def read(page: str) -> str | None:
        try:
            return read_page(wiki, page).text
        except (DossierError, OSError):
            return None

    now = datetime.now(UTC).astimezone()
    lines = [f"Now: {now:%A %d %B %Y, %I:%M %p %Z}."]
    if (here := place.where(settings.data_dir)) is not None:
        lines.append(place.line(here))
    lines += [
        "",
        "What you know about Don:",
        known(read) or "(nothing yet)",
        "",
        "Today so far:",
        session(conn) or "(nothing yet today)",
    ]
    return "\n".join(lines)


def recall(settings: Settings, query: str) -> str:
    """What Cognee kept that bears on `query`. Empty when memory is not ready."""
    if importlib.util.find_spec("cognee") is None or not query.strip():
        return ""
    started = time.perf_counter()
    try:
        found = asyncio.run(_recall(settings, query.strip()))
    except Exception as exc:
        log.warning("memory_recall_failed", error=type(exc).__name__)
        found = None
    text = _as_text(found)[:1500]
    observe.record(
        "memory.recall",
        (time.perf_counter() - started) * 1000,
        **{"borgata.memory.found": bool(text)},
    )
    return text


def remember_day(settings: Settings, text: str) -> bool:
    """Hand Cognee one whole day. Only the nightly digest calls this."""
    if importlib.util.find_spec("cognee") is None:
        log.info("memory_unavailable")
        return False
    asyncio.run(_remember(settings, text))
    return True


def _session_line(row: sqlite3.Row) -> str:
    at = _local_clock(str(row["answered_at"] or ""))
    said = " ".join(str(row["spoken"] or row["answer"] or "").split())
    if len(said) > 220:
        said = said[:219].rsplit(" ", 1)[0] + "…"
    return f"{at} Don: {row['question']} / Jimmy: {said}"


def _local_clock(value: str) -> str:
    try:
        then = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[11:16]
    local = (then if then.tzinfo else then.replace(tzinfo=UTC)).astimezone()
    return f"{local.hour % 12 or 12}:{local:%M} {'AM' if local.hour < 12 else 'PM'}"


def _body(page: str) -> str:
    """A page without its frontmatter."""
    if page.startswith("---"):
        _, _, rest = page[3:].partition("\n---")
        return rest.lstrip("\n").strip()
    return page.strip()


def _configure(settings: Settings) -> None:
    """Local Ollama only. The chat does not go to a hosted model."""
    local = settings.crews.local
    root = settings.data_dir / "cognee"
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "system").mkdir(parents=True, exist_ok=True)
    base = local.ollama_url.rstrip("/")
    os.environ["LLM_PROVIDER"] = "ollama"
    os.environ["LLM_MODEL"] = local.model
    os.environ["LLM_ENDPOINT"] = base + "/v1"
    os.environ["LLM_API_KEY"] = "ollama"
    os.environ["EMBEDDING_PROVIDER"] = "ollama"
    os.environ["EMBEDDING_MODEL"] = settings.old_jobs.embed_model
    os.environ["EMBEDDING_ENDPOINT"] = settings.old_jobs.embed_url.rstrip("/") + "/api/embed"
    os.environ["EMBEDDING_DIMENSIONS"] = "768"
    os.environ["DATA_ROOT_DIRECTORY"] = str(root / "data")
    os.environ["SYSTEM_ROOT_DIRECTORY"] = str(root / "system")


async def _remember(settings: Settings, text: str) -> None:
    _configure(settings)
    import cognee  # type: ignore[import-not-found]

    await cognee.remember(text, dataset_name=DATASET)


async def _recall(settings: Settings, query: str) -> Any:
    _configure(settings)
    import cognee  # type: ignore[import-not-found]

    return await cognee.search(
        query,
        datasets=[DATASET],
        only_context=True,
        top_k=8,
    )


def _as_text(found: Any) -> str:
    if found is None:
        return ""
    if isinstance(found, str):
        return " ".join(found.split())
    if isinstance(found, list):
        return "\n".join(part for part in (_as_text(item) for item in found) if part)
    if isinstance(found, dict):
        for key in ("text", "answer", "content"):
            if found.get(key):
                return _as_text(found[key])
        return ""
    return " ".join(str(found).split())
