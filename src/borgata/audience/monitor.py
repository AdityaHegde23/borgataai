"""What the Jimmy tab shows: each spoken turn as stages, with times. Read only.

The ear's spans carry the question id; the turn's spans carry the hit id, and
`questions.hit_id` joins the two. Only the tail of the trace file is read. No
language model is imported here; the Books call it on every refresh.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from borgata import observe
from borgata.audience import memory
from borgata.audience.backends import Backends
from borgata.config import Settings
from borgata.db import family
from borgata.dossier import NOTEBOOK, DossierError, dossier_dir
from borgata.dossier.search import read_page

TAIL_BYTES = 3_000_000
TURNS = 15
_FINISH = {"answer_audience", "end_tick"}


@dataclass(frozen=True)
class Span:
    name: str
    at: datetime
    ms: float
    attrs: dict[str, Any]

    @property
    def start(self) -> datetime:
        return self.at - timedelta(milliseconds=self.ms)


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    ms: float | None
    detail: str
    in_voice: bool = True  # counts toward time-to-voice


@dataclass(frozen=True)
class ToolCall:
    name: str
    ms: float
    status: str


@dataclass
class Turn:
    qid: str
    question: str
    spoken: str
    asked_at: str
    status: str
    answered_by: str
    stages: list[Stage] = field(default_factory=list)
    tools: list[ToolCall] = field(default_factory=list)
    model_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    ear: str = ""
    mouth: str = ""
    brain: str = ""

    @property
    def to_voice_ms(self) -> float | None:
        parts = [s.ms for s in self.stages if s.in_voice]
        if not parts or any(p is None for p in parts):
            return None
        return float(sum(p for p in parts if p is not None))

    def stage(self, key: str) -> Stage | None:
        return next((s for s in self.stages if s.key == key), None)

    def shares(self) -> list[tuple[Stage, float]]:
        """Each timed stage with its share of the whole, for the waterfall bar."""
        timed = [s for s in self.stages if s.ms]
        total = sum(s.ms or 0 for s in timed) or 1.0
        return [(s, (s.ms or 0) / total * 100) for s in timed]


@dataclass(frozen=True)
class Compare:
    stage: str
    backend: str
    turns: int
    median_ms: float


@dataclass(frozen=True)
class Engine:
    part: str
    name: str
    ready: bool
    note: str


@dataclass
class Board:
    turns: list[Turn]
    events: list[Span]
    compare: list[Compare]
    engines: list[Engine]
    stats: dict[str, Any]
    memory: dict[str, Any]
    lfm_missing: bool = False


def board(conn: sqlite3.Connection, settings: Settings, want: Backends) -> Board:
    spans = read_spans(observe.trace_file(settings.data_dir))
    turns = recent_turns(conn, settings, spans)
    return Board(
        turns=turns,
        events=[s for s in spans if s.name.startswith("ear.")][-40:][::-1],
        compare=compare(turns),
        engines=engines(settings, want),
        stats=_stats(conn, turns, spans),
        memory=memory_view(conn, settings),
        lfm_missing=lfm_missing(want),
    )


def read_spans(path: Path, tail_bytes: int = TAIL_BYTES) -> list[Span]:
    if not path.is_file():
        return []
    with path.open("rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(0, size - tail_bytes))
        raw = handle.read().decode("utf-8", errors="replace")
    lines = raw.splitlines()
    if size > tail_bytes and lines:
        lines = lines[1:]  # the first line is probably cut
    out = []
    for line in lines:
        span = _span(line)
        if span is not None:
            out.append(span)
    return out


def recent_turns(
    conn: sqlite3.Connection, settings: Settings, spans: list[Span], limit: int = TURNS
) -> list[Turn]:
    by_question: dict[str, list[Span]] = defaultdict(list)
    by_hit: dict[str, list[Span]] = defaultdict(list)
    for span in spans:
        if q := span.attrs.get("borgata.question"):
            by_question[str(q)].append(span)
        if h := span.attrs.get("borgata.hit_id"):
            by_hit[str(h)].append(span)
    rows = conn.execute(
        "SELECT q.*, h.started_at AS hit_started, h.model AS hit_model, h.crew AS hit_crew "
        "FROM questions q LEFT JOIN hits h ON h.id = q.hit_id "
        "WHERE q.channel = 'audience' ORDER BY q.created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    hold = float(settings.audience.silence_ms)
    return [
        _turn(row, by_question[row["id"]], by_hit.get(row["hit_id"] or "", []), hold)
        for row in rows
    ]


def _turn(row: sqlite3.Row, ear: list[Span], work: list[Span], hold_ms: float) -> Turn:
    turn = Turn(
        qid=row["id"],
        question=row["question"],
        spoken=row["spoken"] or "",
        asked_at=row["created_at"],
        status=row["status"],
        answered_by=row["answered_by"] or "",
    )
    named = {s.name: s for s in ear}
    wake, capture, stt = named.get("ear.wake"), named.get("ear.capture"), named.get("ear.stt")
    front = named.get("ear.front")
    speak = next(
        (s for s in ear if s.name == "ear.speak" and s.attrs.get("borgata.ear.kind") == "answer"),
        None,
    )
    turn.ear = str(stt.attrs.get("borgata.ear.backend", "")) if stt else ""
    turn.mouth = str(speak.attrs.get("borgata.ear.backend", "")) if speak else ""
    mode = str(wake.attrs.get("borgata.ear.mode", "")) if wake else ""
    asked = _parse(row["created_at"])
    answered = _parse(row["answered_at"])
    turn.stages.append(
        Stage(
            "wake",
            "Jimmy",
            0.0 if wake else None,
            "follow-up, no name" if mode == "follow" else "heard his name",
        )
    )
    turn.stages.append(
        Stage(
            "you",
            "You",
            hold_ms if capture else None,
            f"{_secs(capture.ms)} of speech · waits {_secs(hold_ms)} of quiet"
            if capture
            else "not timed",
        )
    )
    turn.stages.append(
        Stage("ear", "Ear", stt.ms if stt else None, _label(turn.ear) if stt else "not timed")
    )
    if row["answered_by"] == "lfm":
        turn.brain = "lfm"
        turn.stages.append(Stage("brain", "Front", front.ms if front else None, "LFM answered it"))
    else:
        _qwen_stages(turn, row, work, asked, answered, front)
    handoff = None
    if speak and answered:
        handoff = max(0.0, (speak.start - answered).total_seconds() * 1000)
    turn.stages.append(Stage("handoff", "Pick-up", handoff, "ear notices the answer"))
    turn.stages.append(
        Stage(
            "mouth",
            "Mouth",
            speak.ms if speak else None,
            f"{_label(turn.mouth)} · {speak.attrs.get('borgata.ear.chars', 0)} chars"
            if speak
            else "not spoken yet",
            in_voice=False,
        )
    )
    return turn


def _qwen_stages(
    turn: Turn,
    row: sqlite3.Row,
    work: list[Span],
    asked: datetime | None,
    answered: datetime | None,
    front: Span | None,
) -> None:
    started = _parse(row["hit_started"])
    queue = (started - asked).total_seconds() * 1000 if started and asked else None
    lead = f" · LFM passed it on in {_secs(front.ms)}" if front else ""
    turn.stages.append(
        Stage("queue", "Queue", queue, "waits for the engine and the agent lane" + lead)
    )
    chats = [s for s in work if s.name == "chat"]
    turn.model_calls = len(chats)
    turn.tokens_in = sum(int(s.attrs.get("gen_ai.usage.input_tokens") or 0) for s in chats)
    turn.tokens_out = sum(int(s.attrs.get("gen_ai.usage.output_tokens") or 0) for s in chats)
    turn.tools = [
        ToolCall(
            str(s.attrs.get("gen_ai.tool.name", "?")),
            s.ms,
            str(s.attrs.get("borgata.tool.status", "ok")),
        )
        for s in work
        if s.name == "execute_tool" and s.attrs.get("gen_ai.tool.name") not in _FINISH
    ]
    recall = sum(s.ms for s in work if s.name == "memory.recall")
    model = str(row["hit_model"] or (chats[0].attrs.get("gen_ai.request.model") if chats else ""))
    turn.brain = model or "qwen"
    think = sum(s.ms for s in chats)
    turn_ms = (answered - started).total_seconds() * 1000 if answered and started else None
    calls = f"{len(chats)} call{'s' if len(chats) != 1 else ''}"
    detail = f"{model or 'model'} · {calls} · {_secs(think)} thinking"
    if recall:
        detail += f" · memory {_secs(recall)}"
    turn.stages.append(Stage("brain", "Brain", turn_ms, detail))


def compare(turns: list[Turn]) -> list[Compare]:
    """Median time per stage for each backend that ran it: the experiment table."""
    groups: dict[tuple[str, str], list[float]] = defaultdict(list)
    for turn in turns:
        for key, backend in (("ear", turn.ear), ("brain", turn.brain), ("mouth", turn.mouth)):
            stage = turn.stage(key)
            if backend and stage and stage.ms is not None:
                groups[(key, backend)].append(stage.ms)
        if (voice := turn.to_voice_ms) is not None:
            groups[("voice", f"{turn.ear or '?'} → {turn.brain or '?'}")].append(voice)
    order = {"ear": 0, "brain": 1, "mouth": 2, "voice": 3}
    return [
        Compare(stage, backend, len(values), statistics.median(values))
        for (stage, backend), values in sorted(
            groups.items(), key=lambda kv: (order[kv[0][0]], kv[0][1])
        )
    ]


def engines(settings: Settings, want: Backends) -> list[Engine]:
    have = {name: importlib.util.find_spec(name) is not None for name in _LIBS}
    cfg = settings.audience
    lfm_name = cfg.lfm_model.partition("@")[0].split("/")[-1]
    slots = (
        (
            "Ear",
            want.ear,
            [
                (
                    "parakeet",
                    "Parakeet TDT 0.6B · Neural Engine",
                    have["silicon_asr"] or have["parakeet_mlx"],
                ),
                ("lfm", f"{lfm_name} · ASR", lfm_ready()),
            ],
        ),
        (
            "Brain",
            want.brain,
            [
                ("qwen", f"{settings.crews.local.model} · Ollama", True),
                ("lfm", "LFM small talk, Qwen the rest", lfm_ready()),
                ("lfm_only", f"{lfm_name} · answers alone", lfm_ready()),
            ],
        ),
        (
            "Mouth",
            want.mouth,
            [
                ("kokoro", f"Kokoro-82M · {cfg.voice}", have["kokoro_mlx"]),
                ("lfm", f"{lfm_name} · TTS", lfm_ready()),
            ],
        ),
    )
    out: list[Engine] = []
    for part, chosen, options in slots:
        chosen_ready = any(key == chosen and ready for key, _n, ready in options)
        for key, name, ready in options:
            out.append(Engine(part, name, ready, _note(key, chosen, ready, chosen_ready)))
    out.append(
        Engine("Memory", "Cognee · local graph", have["cognee"], "nightly write, recall by day")
    )
    return out


def lfm_ready() -> bool:
    """Everything `ear.lfm` imports is installed; otherwise every LFM slot falls back."""
    return all(importlib.util.find_spec(name) is not None for name in _LFM_LIBS)


def lfm_missing(want: Backends) -> bool:
    """Don picked LFM somewhere, but it can't load, so the default is standing in."""
    picked = (want.ear, want.mouth, want.brain)
    return any(p in ("lfm", "lfm_only") for p in picked) and not lfm_ready()


_LIBS = ("silicon_asr", "parakeet_mlx", "kokoro_mlx", "cognee")
_LFM_LIBS = ("torch", "transformers", "soundfile", "sounddevice", "truststore")


def memory_view(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    from borgata.audience.digest import last_digest

    wiki = dossier_dir(settings.dossiers_root, NOTEBOOK) / "wiki"

    def page(key: str) -> str:
        try:
            return memory._body(read_page(wiki, memory.PAGES[key]).text)
        except (DossierError, OSError):
            return ""

    now = datetime.now(UTC).astimezone()
    run_at = now.replace(hour=settings.audience.digest_hour, minute=30, second=0, microsecond=0)
    if run_at <= now:
        run_at += timedelta(days=1)
    today = memory.session(conn)
    return {
        "today": today.count("\n") + 1 if today else 0,
        "last": last_digest(conn),
        "next": run_at.astimezone(UTC).isoformat(),
        "morning": page("morning"),
        "character": page("character"),
        "people": page("people"),
        "ongoing": page("ongoing"),
        "profile": page("profile"),
        "mark": family.get(conn, "jimmy_digest_through"),
    }


def live_stage(phase: str, turn: Turn | None) -> str:
    """Which node glows for the ear's current phase."""
    if phase == "hearing":
        return "you"
    if phase == "thinking":
        queue = turn.stage("queue") if turn else None
        return "queue" if queue is not None and queue.ms is None else "brain"
    if phase == "speaking":
        return "mouth"
    if phase in ("listening", "follow"):
        return "wake"
    return ""


def _stats(conn: sqlite3.Connection, turns: list[Turn], spans: list[Span]) -> dict[str, Any]:
    start = datetime.now(UTC).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    start_utc = start.astimezone(UTC)
    asked = conn.execute(
        "SELECT COUNT(*) FROM questions WHERE channel = 'audience' AND created_at >= ?",
        (start_utc.strftime("%Y-%m-%dT%H:%M:%S"),),
    ).fetchone()[0]
    voices = [t.to_voice_ms for t in turns if t.to_voice_ms is not None]
    brains = [s.ms for t in turns if (s := t.stage("brain")) and s.ms is not None]
    stts = [s.ms for t in turns if (s := t.stage("ear")) and s.ms is not None]
    dropped = sum(1 for s in spans if s.name == "ear.dropped" and s.at >= start_utc)
    return {
        "today": int(asked),
        "voice": statistics.median(voices) if voices else None,
        "brain": statistics.median(brains) if brains else None,
        "stt": statistics.median(stts) if stts else None,
        "dropped": dropped,
    }


def _span(line: str) -> Span | None:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        return None
    at = _parse(raw.get("time"))
    if at is None or not isinstance(raw.get("name"), str):
        return None
    attrs = raw.get("attributes")
    return Span(
        raw["name"],
        at,
        float(raw.get("duration_ms") or 0),
        attrs if isinstance(attrs, dict) else {},
    )


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        then = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return then if then.tzinfo else then.replace(tzinfo=UTC)


def _secs(ms: float) -> str:
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms"


def _label(backend: str) -> str:
    return {"parakeet": "Parakeet", "lfm": "LFM3", "kokoro": "Kokoro", "say": "Mac voice"}.get(
        backend, backend or "?"
    )


def _note(key: str, chosen: str, ready: bool, chosen_ready: bool) -> str:
    if key == chosen:
        return "in use" if ready else "chosen · not installed"
    if not key.startswith("lfm") and not chosen_ready and ready:
        return "in use · standing in"
    return ""
