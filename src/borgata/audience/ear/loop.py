"""The Audience daemon. Hears one utterance, queues one question, speaks the answer.

`borgata stop`, lay low, and the Books mute close the mic. Audio is not stored.
The engine is the only thing that runs the model, on the local agent lane.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog

from borgata import observe
from borgata.audience.backends import Backends, chosen
from borgata.audience.ear.front import decide
from borgata.audience.ear.hearing import Heard, Hearing, Mouth
from borgata.audience.ear.jimmy import drop_name, to_don, wake_only
from borgata.clock import now_iso
from borgata.config import Settings
from borgata.db import family, ledger, whispers
from borgata.db.connection import connect
from borgata.db.tx import transaction
from borgata.omerta_watch import check as omerta_check

log = structlog.get_logger(__name__)

ACTOR = "audience"
SPOKEN_CAP = 1600


EAR_KEY = "audience_ear"
_HEARTBEAT_S = 2.0
Front = Callable[[str], tuple[str, str]]


@dataclass
class EarState:
    waiting: str | None = None
    follow_until: datetime | None = None
    phase: str = ""
    published_at: datetime | None = None
    broken: bool = False
    voiced: set[str] = field(default_factory=set)


_SAY_FOR = timedelta(minutes=10)


def _cue(mouth: Mouth, kind: str) -> None:
    cue = getattr(mouth, "cue", None)
    if not callable(cue):
        return
    try:
        cue(kind)
    except Exception:
        log.exception("ear_cue_failed")


def unspoken(conn: sqlite3.Connection, now: datetime, voiced: set[str]) -> str | None:
    """An audience answer from the last few minutes that has not been said yet."""
    row = conn.execute(
        "SELECT id, answered_at FROM questions WHERE channel = 'audience' AND status = 'answered' "
        "AND coalesce(spoken, answer, '') != '' ORDER BY answered_at DESC LIMIT 1"
    ).fetchone()
    if row is None or row["id"] in voiced or not row["answered_at"]:
        return None
    try:
        answered = datetime.fromisoformat(row["answered_at"])
    except ValueError:
        return None
    if answered.tzinfo is None:
        answered = answered.replace(tzinfo=UTC)
    if answered > now or now - answered > _SAY_FOR:
        return None
    return str(row["id"])


def mic_open(conn: sqlite3.Connection) -> bool:
    """False when Don stopped the family, is lying low, or muted Jimmy."""
    if family.get(conn, "stopped") == "1":
        return False
    if family.lying_low(conn):
        return False
    return family.get(conn, "audience_muted") != "1"


def lane_busy(conn: sqlite3.Connection, settings: Settings) -> bool:
    """The Underboss crew's agent lane is full, so this question will wait."""
    crew = settings.engine.underboss_crew
    lanes = (
        settings.engine.local_agent_lanes if crew == "local" else settings.engine.claude_agent_lanes
    )
    running = conn.execute(
        "SELECT COUNT(*) FROM hits WHERE status = 'running' "
        "AND role IN ('consigliere', 'underboss') AND crew = ?",
        (crew,),
    ).fetchone()
    return int(running[0]) >= lanes


def enqueue(conn: sqlite3.Connection, question: str) -> str:
    """One audience question plus a whisper. The engine spawns the turn."""
    qid = "q-" + uuid.uuid4().hex[:10]
    with transaction(conn):
        conn.execute(
            "INSERT INTO questions (id, question, channel, created_at) "
            "VALUES (?, ?, 'audience', ?)",
            (qid, question, now_iso()),
        )
        ledger.write(conn, "don", "audience_asked", detail={"id": qid})
        whispers.add(conn, "audience", payload={"id": qid})
    return qid


def answer_here(conn: sqlite3.Connection, question: str, words: str) -> str:
    """Small talk the front answered. Ledgered like any answer; no turn is started."""
    qid = "q-" + uuid.uuid4().hex[:10]
    at = now_iso()
    with transaction(conn):
        conn.execute(
            "INSERT INTO questions (id, question, answer, spoken, status, answered_by, "
            "created_at, answered_at, channel, follow) "
            "VALUES (?, ?, ?, ?, 'answered', 'lfm', ?, ?, 'audience', 'high')",
            (qid, question, words, words, at, at),
        )
        ledger.write(conn, "don", "audience_asked", detail={"id": qid})
        ledger.write(conn, ACTOR, "audience_answered_by_lfm", detail={"id": qid})
    return qid


_ALOUD = ("sing", "song", "poem", "recite", "lullaby", "story")


def spoken_of(conn: sqlite3.Connection, question_id: str) -> str | None:
    """The line to say once the turn has answered, or None while it is open.

    A song, poem, or story is the whole answer. A normal reply is the short
    `spoken` line. Either way the markup is taken out before Kokoro sees it.
    """
    row = conn.execute(
        "SELECT status, spoken, answer, question FROM questions WHERE id = ?", (question_id,)
    ).fetchone()
    if row is None or row["status"] != "answered":
        return None
    spoken = (row["spoken"] or "").strip()
    answer = (row["answer"] or "").strip()
    if _read_aloud(row["question"] or "") and len(answer) > len(spoken):
        text = answer
    else:
        text = spoken or answer
    text = _plain(text)
    if not text:
        return None
    if len(text) <= SPOKEN_CAP:
        return text
    cut = text[: SPOKEN_CAP - 1].rsplit(" ", 1)[0]
    return (cut or text[: SPOKEN_CAP - 1]) + "."


_NO = {
    "no",
    "nope",
    "nah",
    "no thanks",
    "no thank you",
    "i'm good",
    "im good",
    "i am good",
    "that's it",
    "thats it",
    "that is it",
    "nothing",
    "nothing else",
    "all good",
}


def follow_of(conn: sqlite3.Connection, question_id: str) -> str:
    """high: wait. mid: ask, then wait. low: quiet until he says Jimmy."""
    row = conn.execute("SELECT follow FROM questions WHERE id = ?", (question_id,)).fetchone()
    level = str(row["follow"]) if row and row["follow"] else "low"
    return level if level in ("high", "mid", "low") else "low"


def _ear_span(span: str, ms: float, question: str | None = None, **attrs: object) -> None:
    observe.record(
        span,
        ms,
        **{"borgata.role": "ear", "borgata.question": question},
        **{f"borgata.ear.{key}": value for key, value in attrs.items()},
    )


def _heard_spans(heard: Heard | None, question: str, mode: str) -> None:
    """The stages before the question was queued, now that it has an id."""
    _ear_span("ear.wake", 0, question, mode=mode)
    if heard is None:
        return
    _ear_span("ear.capture", heard.speech_ms, question)
    _ear_span("ear.stt", heard.stt_ms, question, backend=heard.backend)


def _say(mouth: Mouth, text: str, question: str | None, kind: str) -> None:
    started = time.perf_counter()
    mouth.speak(text)
    _ear_span(
        "ear.speak",
        (time.perf_counter() - started) * 1000,
        question,
        backend=getattr(mouth, "backend", "unknown"),
        chars=len(text),
        kind=kind,
    )


def _declines(text: str) -> bool:
    folded = " ".join(text.casefold().replace("\u2019", "'").split()).strip(" .!?,")
    return folded in _NO


def _read_aloud(question: str) -> bool:
    folded = question.casefold()
    return any(word in folded for word in _ALOUD)


def _plain(text: str) -> str:
    text = re.sub(r"[\U0001F000-\U0001FAFF🎵🎶*_#]", "", text)
    return " ".join(text.split())


def publish(conn: sqlite3.Connection, state: EarState, phase: str, now: datetime) -> None:
    """Tell the Books what the ear is doing. A heartbeat, not a ledger row."""
    recent = (
        state.published_at is not None and (now - state.published_at).total_seconds() < _HEARTBEAT_S
    )
    if phase == state.phase and recent:
        return
    if phase != state.phase:
        log.info("ear_phase", phase=phase)
        observe.record("ear.phase", 0, **{"borgata.role": "ear", "borgata.ear.phase": phase})
    with transaction(conn):
        family.put_json(conn, EAR_KEY, {"phase": phase, "at": now.isoformat()})
    state.phase = phase
    state.published_at = now


def tick(
    conn: sqlite3.Connection,
    settings: Settings,
    hearing: Hearing,
    mouth: Mouth,
    state: EarState,
    now: datetime,
    *,
    front: Front | None = None,
    rule: bool = True,
) -> None:
    """One pass: speak a ready answer, or take one utterance. Never both.

    With `front`, LFM may answer first. `rule` keeps work, memory and the world from it.
    """
    if not mic_open(conn):
        publish(conn, state, "closed", now)
        return
    if state.waiting is None:
        state.waiting = unspoken(conn, now, state.voiced)
    if state.waiting:
        _speak_ready(conn, settings, mouth, state, now)
        return
    in_follow = state.follow_until is not None and now < state.follow_until
    if state.broken:
        publish(conn, state, "trouble", now)
    else:
        publish(conn, state, "follow" if in_follow else "listening", now)
    if hasattr(hearing, "on_speech"):

        def _heard_you() -> None:
            publish(conn, state, "hearing", datetime.now(UTC))

        hearing.on_speech = _heard_you  # type: ignore[attr-defined]
    text = hearing.listen(addressed=not in_follow)
    heard: Heard | None = getattr(hearing, "last", None)
    state.broken = False
    if not text:
        if heard is not None and heard.dropped:
            _ear_span("ear.dropped", heard.stt_ms, backend=heard.backend)
        return
    if wake_only(text, settings.audience.name):
        log.info("ear_wake")
        _ear_span("ear.wake_only", 0)
        state.follow_until = now + timedelta(seconds=settings.audience.followup_s)
        publish(conn, state, "follow", now)
        _cue(mouth, "listen")
        return
    text = drop_name(text, settings.audience.name)
    if in_follow and _declines(text):
        state.follow_until = None
        publish(conn, state, "listening", now)
        return
    log.info("ear_heard", chars=len(text), addressed=not in_follow)
    _ear_span("ear.heard", 0, chars=len(text), addressed=not in_follow)
    _cue(mouth, "done")
    problem = omerta_check(conn, text, actor=ACTOR, where="audience")
    if problem:
        log.info("ear_refused", reason="omerta")
        _ear_span("ear.refused", 0, reason="omerta")
        _say(mouth, settings.audience.refuse_line, None, "refuse")
        return
    mode = "follow" if in_follow else "name"
    publish(conn, state, "thinking", datetime.now(UTC))
    if front is not None and _answered_in_front(conn, text, front, heard, mode, state, rule):
        publish(conn, state, "speaking", now)
        return
    busy = lane_busy(conn, settings)
    state.waiting = enqueue(conn, text)
    _heard_spans(heard, state.waiting, mode)
    log.info("ear_queued", question=state.waiting)
    state.follow_until = None
    publish(conn, state, "thinking", now)
    # The question is already queued, so Qwen starts while he says this.
    if busy:
        log.info("ear_waiting", reason="lane")
        _ear_span("ear.waiting", 0, reason="lane")
        _say(mouth, settings.audience.moment_line, None, "moment")
    elif lines := settings.audience.ack_lines:
        _say(mouth, lines[len(state.voiced) % len(lines)], None, "ack")


def _answered_in_front(
    conn: sqlite3.Connection,
    text: str,
    front: Front,
    heard: Heard | None,
    mode: str,
    state: EarState,
    rule: bool = True,
) -> bool:
    """LFM answered small talk itself. False sends the question on to Qwen."""
    reply = decide(text, front, cap=SPOKEN_CAP, rule=rule)
    if reply.kind == "answer":
        cleaned = to_don(reply.text)
        reply = (
            type(reply)("answer", cleaned, reply.ms, reply.reason)
            if cleaned
            else type(reply)("escalate", text, reply.ms, "model")
        )
    if reply.kind == "answer" and omerta_check(conn, reply.text, actor=ACTOR, where="audience"):
        reply = type(reply)("escalate", text, reply.ms, "omerta")
    if reply.kind != "answer":
        _ear_span("ear.front", reply.ms, None, decision="qwen", reason=reply.reason, rule=rule)
        return False
    qid = answer_here(conn, text, reply.text)
    _heard_spans(heard, qid, mode)
    _ear_span("ear.front", reply.ms, qid, decision="answer", reason=reply.reason, rule=rule)
    state.waiting = qid
    state.follow_until = None
    return True


def _speak_ready(
    conn: sqlite3.Connection, settings: Settings, mouth: Mouth, state: EarState, now: datetime
) -> None:
    assert state.waiting is not None
    spoken = spoken_of(conn, state.waiting)
    if not spoken:
        publish(conn, state, "thinking", now)
        return
    publish(conn, state, "speaking", now)
    log.info("ear_spoke", question=state.waiting, chars=len(spoken))
    _say(mouth, spoken, state.waiting, "answer")
    level = follow_of(conn, state.waiting)
    state.voiced.add(state.waiting)
    state.waiting = None
    if level == "mid":
        _say(mouth, "Do you need anything else?", None, "follow")
    if level == "low":
        state.follow_until = None
        publish(conn, state, "listening", now)
    else:
        state.follow_until = now + timedelta(seconds=settings.audience.conversation_s)
        publish(conn, state, "follow", now)


_FRONT_PERSONA = (
    "You are Jimmy, Don's right hand. Answer small talk in one or two short spoken "
    "sentences. For anything else, call ask_jimmy."
)


def _front_for(settings: Settings, brain: str) -> Front | None:
    if brain not in ("lfm", "lfm_only"):
        return None
    from borgata.audience.ear import lfm

    try:
        lfm.require()
        lfm.warm(settings.audience.lfm_model, settings.audience.lfm_voice)
    except lfm.LfmUnavailable as exc:
        log.warning("front_lfm_unavailable", error=str(exc))
        return None
    model_id = settings.audience.lfm_model
    if brain == "lfm":
        persona = _prompt(settings, "front.md", _FRONT_PERSONA)
        return lambda text: lfm.front(text, model_id, persona)
    solo = _prompt(settings, "solo.md", _FRONT_PERSONA)

    def alone(text: str) -> tuple[str, str]:
        from borgata.audience import memory

        conn = connect(settings.db_path)
        try:
            brief = memory.on_hand(conn, settings)
            prior = memory.recent(conn)
        finally:
            conn.close()
        heard = f"Don just said: {text}"
        if prior:
            heard = (
                "The last thing you two said. A short reply from him is about this:\n"
                f"{prior}\n\n{heard}"
            )
        return lfm.front(heard, model_id, f"{solo.strip()}\n\n{brief}", max_new_tokens=600)

    return alone


def _prompt(settings: Settings, name: str, default: str) -> str:
    path = settings.home / "config" / "jimmy" / "prompts" / name
    return path.read_text() if path.is_file() else default


def _refit(settings: Settings, hearing: Hearing, mouth: Mouth, want: Backends) -> Mouth:
    """Swap the ear's transcriber and the mouth to Don's choice. The mic stays open."""
    from borgata.audience.ear.hearing import PipelineHearing
    from borgata.audience.ear.speech import make_mouth, transcriber

    if isinstance(hearing, PipelineHearing) and hearing.backend != want.ear:
        hearing.use(*transcriber(settings, want.ear))
    if getattr(mouth, "backend", want.mouth) != want.mouth:
        mouth = make_mouth(settings, want.mouth)
    log.info("ear_backends", ear=want.ear, mouth=want.mouth, brain=want.brain)
    return mouth


def run(
    settings: Settings,
    *,
    hearing: Hearing | None = None,
    mouth: Mouth | None = None,
    sleep: Callable[[float], None] = time.sleep,
    ticks: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> None:
    """Listen until stopped. `ticks` bounds a test or `borgata audience run --once`."""
    clock = clock or (lambda: datetime.now(UTC))
    observe.configure(settings.data_dir)
    log.info("ear_start", name=settings.audience.name, voice=settings.audience.voice)
    _ear_span("ear.start", 0, name=settings.audience.name, voice=settings.audience.voice)
    state = EarState()
    done = 0
    fitted: Backends | None = None
    front: Front | None = None
    front_tried = False
    while ticks is None or done < ticks:
        conn = connect(settings.db_path)
        try:
            want = chosen(conn, settings)
        finally:
            conn.close()
        if hearing is None or mouth is None:
            from borgata.audience.ear.speech import SpeechUnavailable, open_speech

            try:
                hearing, mouth = open_speech(settings, want.ear, want.mouth)
            except SpeechUnavailable as exc:
                log.error("audience_unavailable", error=str(exc))
                if ticks is not None:
                    raise
                sleep(30)
                continue
            fitted = want
        if want != fitted:
            mouth = _refit(settings, hearing, mouth, want)
            fitted = want
            front, front_tried = None, False
        if not front_tried:
            front, front_tried = _front_for(settings, want.brain), True
        conn = connect(settings.db_path)
        try:
            tick(
                conn,
                settings,
                hearing,
                mouth,
                state,
                clock(),
                front=front,
                rule=want.brain != "lfm_only",
            )
        except Exception:
            log.exception("audience_tick_failed")
            state.broken = True
            with contextlib.suppress(Exception):
                publish(conn, state, "trouble", clock())
        finally:
            conn.close()
        done += 1
        if ticks is None or done < ticks:
            sleep(0.2 if state.waiting else 0.05)
