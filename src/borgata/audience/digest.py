"""The nightly digest: the long memory. Reads the whole day at once, while Don sleeps.

The local model sees the day's exchanges and the profile it wrote before, and
returns the whole profile again, merged: who Don is, who he talks to and how,
what is ongoing, and how Jimmy should be with him. Code caps every field, writes
the notebook pages (Omertà scans each one), and gives Cognee the day as one
document. One retry, then a deterministic fallback that only writes the day page.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import structlog
from pydantic import BaseModel, Field, ValidationError

from borgata import omerta_watch
from borgata.audience import memory
from borgata.clock import now_iso
from borgata.config import Settings
from borgata.db import family, ledger
from borgata.db.tx import transaction
from borgata.dossier import NOTEBOOK, DossierError, create_skeleton, dossier_dir
from borgata.dossier.tools import DossierTools

log = structlog.get_logger(__name__)

ACTOR = "jimmy_digest"
MARK = "jimmy_digest_through"
LAST = "jimmy_digest_last"
MAX_EXCHANGES = 200
TRANSCRIPT_CAP = 40_000
PROMPT = ("config", "jimmy", "prompts", "digest.md")

Line = Annotated[str, Field(max_length=240)]
Ask = Callable[[str, str], str]


class Person(BaseModel):
    name: str = Field(max_length=80)
    relation: str = Field(default="", max_length=120)
    how_don_talks: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=400)


class Digest(BaseModel):
    day: str = Field(max_length=800)
    morning: str = Field(default="", max_length=400)
    character: str = Field(default="", max_length=1500)
    profile: list[Line] = Field(default_factory=list, max_length=40)
    patterns: list[Line] = Field(default_factory=list, max_length=20)
    ongoing: list[Line] = Field(default_factory=list, max_length=25)
    people: list[Person] = Field(default_factory=list, max_length=40)


@dataclass(frozen=True)
class DigestResult:
    exchanges: int
    mode: str  # model | fallback | nothing
    pages: tuple[str, ...]
    cognee: bool


def run_digest(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    ask: Ask | None = None,
    fallback: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> DigestResult:
    """Digest every exchange since the last digest. Safe to run twice."""
    rows = _since_mark(conn)
    if not rows:
        log.info("digest_nothing_new")
        return DigestResult(0, "nothing", (), False)
    _wait_for_lane(conn, settings, sleep)
    notebook = _notebook(conn, settings)
    transcript = _transcript(rows)
    before = memory.known(lambda page: _read(notebook, page))
    digest: Digest | None = None
    if not fallback:
        digest = _ask_model(ask or _ollama(settings), _system(settings), before, transcript)
    mode = "model" if digest is not None else "fallback"
    day = _local_day(str(rows[-1]["answered_at"]))
    pages = _write_pages(notebook, day, rows, digest)
    kept = _to_cognee(settings, day, digest, transcript)
    with transaction(conn):
        family.put(conn, MARK, str(rows[-1]["answered_at"]))
        family.put_json(
            conn,
            LAST,
            {"at": now_iso(), "day": day, "exchanges": len(rows), "mode": mode, "cognee": kept},
        )
        ledger.write(
            conn,
            ACTOR,
            "jimmy_digest",
            detail={"exchanges": len(rows), "mode": mode, "pages": len(pages), "cognee": kept},
        )
    log.info("digest_done", exchanges=len(rows), mode=mode, pages=len(pages))
    return DigestResult(len(rows), mode, tuple(pages), kept)


def last_digest(conn: sqlite3.Connection) -> dict[str, object] | None:
    raw = family.get_json(conn, LAST)
    return raw if isinstance(raw, dict) else None


def _since_mark(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    mark = family.get(conn, MARK) or ""
    rows = conn.execute(
        "SELECT id, question, answer, spoken, answered_at, answered_by FROM questions "
        "WHERE channel = 'audience' AND status = 'answered' AND answered_at > ? "
        "ORDER BY answered_at DESC LIMIT ?",
        (mark, MAX_EXCHANGES),
    ).fetchall()
    return list(reversed(rows))


def _wait_for_lane(
    conn: sqlite3.Connection, settings: Settings, sleep: Callable[[float], None]
) -> None:
    """The digest uses the same local model; let a running agent tick finish first."""
    deadline = time.monotonic() + settings.audience.digest_wait_min * 60
    while time.monotonic() < deadline:
        busy = conn.execute(
            "SELECT 1 FROM hits WHERE status = 'running' "
            "AND role IN ('consigliere', 'underboss') AND crew = 'local' LIMIT 1"
        ).fetchone()
        if busy is None:
            return
        sleep(30)
    log.warning("digest_lane_still_busy")


def _transcript(rows: list[sqlite3.Row]) -> str:
    lines = []
    for row in rows:
        answer = " ".join(str(row["answer"] or row["spoken"] or "").split())
        if len(answer) > 600:
            answer = answer[:599].rsplit(" ", 1)[0] + "…"
        stamp = str(row["answered_at"] or "")[:16].replace("T", " ")
        lines.append(f"[{stamp} UTC] Don: {row['question']}\nJimmy: {answer}")
    text = "\n\n".join(lines)
    return text[-TRANSCRIPT_CAP:]


def _system(settings: Settings) -> str:
    path = settings.home.joinpath(*PROMPT)
    return path.read_text() if path.is_file() else _SYSTEM


_SYSTEM = (
    "You keep Jimmy's memory of Don. Read the day and the profile, and return the whole "
    "profile again, merged and deduplicated, as JSON matching the schema."
)


def _ask_model(ask: Ask, system: str, before: str, transcript: str) -> Digest | None:
    prompt = (
        "What Jimmy knew before today:\n"
        + (before or "(nothing yet)")
        + "\n\nToday's conversations:\n"
        + transcript
        + "\n\nReturn JSON with keys: day, morning, character, profile, patterns, ongoing, "
        "people (name, relation, how_don_talks, notes)."
    )
    problem = ""
    for _attempt in range(2):
        try:
            raw = ask(system, prompt + problem)
            return Digest.model_validate_json(_json_part(raw))
        except (ValidationError, ValueError) as exc:
            problem = f"\n\nYour last reply was not valid: {str(exc)[:400]}. Reply with JSON only."
        except Exception as exc:
            log.warning("digest_model_failed", error=type(exc).__name__)
            return None
    return None


def _json_part(raw: str) -> str:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    return raw[start : end + 1]


def _ollama(settings: Settings) -> Ask:
    def ask(system: str, prompt: str) -> str:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_ollama import ChatOllama

        local = settings.crews.local
        model = ChatOllama(
            model=local.model,
            base_url=local.ollama_url,
            temperature=0.2,
            num_ctx=local.num_ctx,
            format=Digest.model_json_schema(),
            reasoning=False,
            keep_alive="10m",
            client_kwargs={"timeout": 900},
        )
        reply = model.invoke([SystemMessage(system), HumanMessage(prompt)])
        return str(reply.content)

    return ask


def _notebook(conn: sqlite3.Connection, settings: Settings) -> DossierTools:
    path = dossier_dir(settings.dossiers_root, NOTEBOOK)
    create_skeleton(path, created_by=ACTOR)

    def scan(text: str) -> list[object]:
        problem = omerta_watch.check(conn, text, actor=ACTOR, where="notebook")
        return [problem] if problem else []

    return DossierTools(conn, NOTEBOOK, path, scan, actor=ACTOR, embedder=None)


def _read(notebook: DossierTools, page: str) -> str | None:
    try:
        return notebook.read_page(page).text
    except DossierError:
        return None


def _write_pages(
    notebook: DossierTools, day: str, rows: list[sqlite3.Row], digest: Digest | None
) -> list[str]:
    source = [f"audience:{day}"]
    pages: dict[str, tuple[str, str, str]] = {
        f"day/{day}": ("day", f"Jimmy's day with Don, {day}", _day_page(day, rows, digest)),
    }
    if digest is not None:
        pages.update(
            {
                memory.PAGES["morning"]: (
                    "morning",
                    "what to bring up this morning",
                    _morning(digest),
                ),
                memory.PAGES["character"]: (
                    "character",
                    "how Jimmy is with Don",
                    "# How to be with Don\n\n" + digest.character.strip() + "\n",
                ),
                memory.PAGES["profile"]: ("profile", "who Don is", _profile(digest)),
                memory.PAGES["people"]: ("people", "who Don talks to, and how", _people(digest)),
                memory.PAGES["ongoing"]: ("ongoing", "what Don has going on", _ongoing(digest)),
            }
        )
    written = []
    for page, (kind, summary, content) in pages.items():
        try:
            notebook.update_page(page, content[:5500], source, kind=kind, summary=summary)
        except DossierError as exc:
            log.warning("digest_page_refused", page=page, error=str(exc)[:200])
            continue
        written.append(page)
    return written


def _day_page(day: str, rows: list[sqlite3.Row], digest: Digest | None) -> str:
    lines = [f"# {day}", ""]
    if digest is not None:
        lines += [digest.day.strip(), ""]
    lines.append(f"{len(rows)} exchange{'s' if len(rows) != 1 else ''}:")
    lines += [f"- {' '.join(str(row['question']).split())[:200]}" for row in rows[-40:]]
    return "\n".join(lines) + "\n"


def _morning(digest: Digest) -> str:
    return "# This morning\n\n" + (digest.morning.strip() or "Nothing to bring up.") + "\n"


def _profile(digest: Digest) -> str:
    lines = ["# Who Don is", ""]
    lines += [f"- {item}" for item in digest.profile]
    if digest.patterns:
        lines += ["", "## How he works", ""] + [f"- {item}" for item in digest.patterns]
    return "\n".join(lines) + "\n"


def _people(digest: Digest) -> str:
    lines = ["# People", ""]
    for person in digest.people:
        head = f"- **{person.name}**" + (f" ({person.relation})" if person.relation else "")
        lines.append(head)
        if person.how_don_talks:
            lines.append(f"  - How Don talks to them: {person.how_don_talks}")
        if person.notes:
            lines.append(f"  - {person.notes}")
    return "\n".join(lines) + "\n"


def _ongoing(digest: Digest) -> str:
    return "\n".join(["# Ongoing", "", *(f"- {item}" for item in digest.ongoing)]) + "\n"


def _to_cognee(settings: Settings, day: str, digest: Digest | None, transcript: str) -> bool:
    summary = digest.day if digest is not None else ""
    document = f"Jimmy and Don, {day}.\n\n{summary}\n\nConversations:\n{transcript}"
    try:
        return memory.remember_day(settings, document)
    except Exception as exc:
        log.warning("digest_cognee_failed", error=type(exc).__name__)
        return False


def _local_day(value: str) -> str:
    try:
        then = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC).astimezone().strftime("%Y-%m-%d")
    return (then if then.tzinfo else then.replace(tzinfo=UTC)).astimezone().strftime("%Y-%m-%d")


def as_json(result: DigestResult) -> str:
    return json.dumps(
        {
            "exchanges": result.exchanges,
            "mode": result.mode,
            "pages": list(result.pages),
            "cognee": result.cognee,
        }
    )
