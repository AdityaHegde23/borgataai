"""Jimmy's Audience: the ear, the notebook, and one bounded turn (§8.10)."""

from __future__ import annotations

import struct
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from borgata.agentshell import Budget
from borgata.audience.ear.hearing import PipelineHearing, capture_utterance
from borgata.audience.ear.jimmy import addresses_jimmy, drop_name, to_don, wake_only
from borgata.audience.ear.loop import SPOKEN_CAP, EarState, enqueue, mic_open, run, spoken_of, tick
from borgata.audience.ear.speech import _tidy_phonemes, choose_voice
from borgata.audience.turn.runner import run_turn
from borgata.audience.turn.tools import NOTEBOOK, audience_tools
from borgata.books.app import create_app
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db.tx import transaction
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.guards import SPOKEN_CAP as GUARD_CAP
from borgata.underboss.agent.shell import brief
from borgata.underboss.agent.tools import BY_NAME, Query
from borgata.underboss.engine.loop import Engine
from tests.conftest import Family
from tests.fakes import Script, call, wire_registry
from tests.test_import_rules import PKG, SRC, transitive_imports
from tests.vetting_fixtures import FAKE_KEY

BASE = "http://127.0.0.1:8765"
NOW = datetime(2026, 10, 25, 15, tzinfo=UTC)


class _Hearing:
    def __init__(self, lines: list[str | None]) -> None:
        self.lines = lines
        self.addressed: list[bool] = []

    def listen(self, *, addressed: bool) -> str | None:
        self.addressed.append(addressed)
        return self.lines.pop(0) if self.lines else None


class _Mouth:
    def __init__(self) -> None:
        self.said: list[str] = []

    def speak(self, text: str) -> None:
        self.said.append(text)


class _Closed:
    def listen(self, *, addressed: bool) -> str | None:
        raise AssertionError("the mic was closed")


def _pcm(level: int, count: int = 16) -> bytes:
    return struct.pack(f"<{count}h", *([level] * count))


def _client(family: Family) -> TestClient:
    return TestClient(create_app(family.settings), base_url=BASE)


def test_the_spoken_cap_is_one_number() -> None:
    assert SPOKEN_CAP == GUARD_CAP


def test_the_next_turn_still_has_the_song(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    from borgata.audience.turn.shell import brief

    monkeypatch.setattr("borgata.audience.memory.recall", lambda _settings, _query: "")

    first = enqueue(family.db, "Can you sing me a song?")
    with transaction(family.db):
        family.db.execute(
            "UPDATE questions SET status = 'answered', answer = ?, answered_at = ? WHERE id = ?",
            ("Jimmy's still here, steady as the ground.", "2026-10-25T19:01:54Z", first),
        )
    enqueue(family.db, "Can you sing me the song again?")
    ctx = UnderbossContext(family.db, family.settings, wire_registry(), "h-x", Budget(6, 1000, 60))
    text = brief(ctx)
    assert "steady as the ground" in text
    assert "sing me the song again" in text


def test_a_song_is_spoken_all_the_way_through(family: Family) -> None:
    qid = enqueue(family.db, "Can you sing me a song?")
    with transaction(family.db):
        family.db.execute(
            "UPDATE questions SET status = 'answered', spoken = ?, answer = ? WHERE id = ?",
            (
                "The sun goes down.",
                "*The sun goes down.*\n\n*Jimmy's still here.*",
                qid,
            ),
        )
    assert spoken_of(family.db, qid) == "The sun goes down. Jimmy's still here."


def test_jimmy_is_the_name() -> None:
    assert addresses_jimmy("Hey Jimmy, what's going on?") == "what's going on?"
    assert addresses_jimmy("Jimmy") == "Jimmy"
    assert addresses_jimmy("hey jimmy") == "hey jimmy"
    assert addresses_jimmy("JIMMY what needs me") == "what needs me"
    assert addresses_jimmy("tell Jimmy the build is red") == "tell Jimmy the build is red"
    assert addresses_jimmy("the weather is nice") is None


def test_espeak_does_not_double_the_r() -> None:
    assert _tidy_phonemes("wˈɛðəɹɹ") == "wˈɛðəɹ"


def test_the_mouth_picks_a_male_neural_voice() -> None:
    listing = (
        "Samantha (English (US)) en_US    # Hello! My name is Samantha.\n"
        "Reed (English (US)) en_US    # Hello! My name is Reed.\n"
        "Flo (English (US)) en_US    # Hello! My name is Flo.\n"
    )
    assert choose_voice(listing) == "Reed (English (US))"
    assert choose_voice("Kathy               en_US    # Hello!\n") == "Daniel"


def test_his_name_alone_is_the_wake_not_the_question() -> None:
    assert wake_only("Jimmy") and wake_only("hey jimmy") and wake_only("gym me")
    assert not wake_only("Jimmy, what's blocked")
    assert not wake_only("tell Jimmy the build is red")
    assert addresses_jimmy("jimmie what's the weather") == "what's the weather"
    assert addresses_jimmy("Jim, how's the weather") == "how's the weather"
    assert addresses_jimmy("the gym is open") is None
    assert drop_name("Jimmy, how come?") == "how come?"
    assert drop_name("which was first, the chicken?") == "which was first, the chicken?"
    assert to_don("Jimmy: The chicken was first.") == "The chicken was first."
    assert to_don("I don't know what you're asking, Jimmy.") == "I don't know what you're asking."


def test_a_noise_spike_is_not_a_question() -> None:
    frames = [_pcm(0)] * 3 + [_pcm(2000)] * 2 + [_pcm(0)] * 4

    def read() -> bytes | None:
        return frames.pop(0) if frames else None

    assert (
        capture_utterance(
            read,
            threshold=500,
            silence_blocks=2,
            idle_blocks=10,
            max_blocks=20,
            min_speech_blocks=4,
        )
        is None
    )


def test_room_noise_does_not_hold_the_mic_open() -> None:
    frames = [_pcm(400)] * 5 + [_pcm(3000)] * 4 + [_pcm(400)] * 3

    def read() -> bytes | None:
        return frames.pop(0) if frames else None

    heard = capture_utterance(
        read, threshold=500, silence_blocks=2, idle_blocks=20, max_blocks=30, min_speech_blocks=2
    )
    assert heard is not None and frames


def test_silence_is_not_an_utterance() -> None:
    frames = [_pcm(0)] * 4

    def read() -> bytes | None:
        return frames.pop(0) if frames else None

    assert (
        capture_utterance(read, threshold=500, silence_blocks=2, idle_blocks=3, max_blocks=10)
        is None
    )


def test_a_quieter_sentence_is_not_cut_off() -> None:
    frames = [_pcm(3000)] * 2 + [_pcm(800)] * 4 + [_pcm(0)] * 3

    def read() -> bytes | None:
        return frames.pop(0) if frames else None

    heard = capture_utterance(
        read, threshold=500, silence_blocks=2, idle_blocks=20, max_blocks=30, min_speech_blocks=2
    )
    assert heard is not None and len(frames) == 1


def test_speech_ends_at_the_quiet() -> None:
    frames = [_pcm(2000)] * 3 + [_pcm(0)] * 2

    def read() -> bytes | None:
        return frames.pop(0) if frames else None

    heard = capture_utterance(read, threshold=500, silence_blocks=2, idle_blocks=5, max_blocks=20)
    assert heard is not None and len(heard) == len(_pcm(0)) * 5


def test_unaddressed_speech_is_dropped(family: Family) -> None:
    hearing, mouth, state = _Hearing([None]), _Mouth(), EarState()
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0
    assert mouth.said == []
    assert hearing.addressed == [True]


def test_jimmy_queues_a_question_and_speaks_the_answer(family: Family) -> None:
    hearing, mouth, state = _Hearing(["what's blocked"]), _Mouth(), EarState()
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    row = family.db.execute("SELECT id, question, channel FROM questions").fetchone()
    assert row["question"] == "what's blocked" and row["channel"] == "audience"
    assert state.waiting == row["id"] and mouth.said == ["On it."]  # said while Qwen starts
    family.db.execute(
        "UPDATE questions SET status = 'answered', spoken = ?, answer = ? WHERE id = ?",
        ("Two jobs are blocked.", "Two jobs are blocked.", row["id"]),
    )
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert mouth.said == ["On it.", "Two jobs are blocked."]
    assert state.waiting is None and state.follow_until is None


def test_saying_his_name_chimes_and_waits_for_the_question(family: Family) -> None:
    hearing, mouth, state = _Hearing(["Jimmy", "what's the weather"]), _Mouth(), EarState()
    mouth.cue = lambda kind: mouth.said.append(f"cue:{kind}")  # type: ignore[method-assign]
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert state.waiting is None and mouth.said == ["cue:listen"]
    assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0
    tick(family.db, family.settings, hearing, mouth, state, NOW + timedelta(seconds=1))
    assert hearing.addressed[-1] is False
    question = family.db.execute("SELECT question FROM questions").fetchone()["question"]
    assert question == "what's the weather" and "cue:done" in mouth.said
    assert state.phase == "thinking"


def test_unmute_still_speaks_the_answer(family: Family) -> None:
    hearing, mouth, state = _Hearing(["what's blocked"]), _Mouth(), EarState()
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    qid = state.waiting
    assert qid is not None
    family_db.put(family.db, "audience_muted", "1")
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert state.waiting == qid and mouth.said == ["On it."]
    family.db.execute("DELETE FROM family WHERE key = 'audience_muted'")
    family.db.execute(
        "UPDATE questions SET status = 'answered', spoken = 'Two.', answer = 'Two.' WHERE id = ?",
        (qid,),
    )
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert mouth.said == ["On it.", "Two."]


def test_a_follow_up_does_not_need_his_name(family: Family) -> None:
    hearing, mouth, state = _Hearing(["what's blocked", "and why"]), _Mouth(), EarState()
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    qid = state.waiting
    assert qid is not None
    family.db.execute(
        "UPDATE questions SET status = 'answered', spoken = 'Two.', answer = 'Two.', "
        "follow = 'high' WHERE id = ?",
        (qid,),
    )
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    later = NOW + timedelta(seconds=2)
    tick(family.db, family.settings, hearing, mouth, state, later)
    assert hearing.addressed[-1] is False
    questions = family.db.execute("SELECT question FROM questions ORDER BY created_at").fetchall()
    assert [q["question"] for q in questions] == ["what's blocked", "and why"]


def test_a_sure_reply_waits_and_a_no_ends_it(family: Family) -> None:
    hearing, mouth, state = _Hearing(["what's blocked", "no"]), _Mouth(), EarState()
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    qid = state.waiting
    assert qid is not None
    family.db.execute(
        "UPDATE questions SET status = 'answered', spoken = 'Two.', answer = 'Two.', "
        "follow = 'high' WHERE id = ?",
        (qid,),
    )
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert state.follow_until == NOW + timedelta(seconds=family.settings.audience.conversation_s)
    tick(family.db, family.settings, hearing, mouth, state, NOW + timedelta(seconds=2))
    assert state.follow_until is None
    assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 1


def test_a_maybe_asks_if_he_needs_anything_else(family: Family) -> None:
    hearing, mouth, state = _Hearing(["what's blocked"]), _Mouth(), EarState()
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    qid = state.waiting
    family.db.execute(
        "UPDATE questions SET status = 'answered', spoken = 'Two.', answer = 'Two.', "
        "follow = 'mid' WHERE id = ?",
        (qid,),
    )
    tick(family.db, family.settings, hearing, mouth, state, NOW)
    assert mouth.said[-2:] == ["Two.", "Do you need anything else?"]
    assert state.follow_until is not None


def test_mute_lay_low_and_stop_close_the_mic(family: Family) -> None:
    for key in ("audience_muted", "lying_low", "stopped"):
        family.db.execute(
            "DELETE FROM family WHERE key IN ('audience_muted', 'lying_low', 'stopped')"
        )
        family_db.put(family.db, key, "1")
        assert mic_open(family.db) is False
        tick(family.db, family.settings, _Closed(), _Mouth(), EarState(), NOW)
        assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0


def test_a_busy_lane_says_one_moment(family: Family) -> None:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="consigliere", model="qwen", racket_id="demo", job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    mouth = _Mouth()
    tick(family.db, family.settings, _Hearing(["hello"]), mouth, EarState(), NOW)
    assert mouth.said == ["One moment."]
    assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 1


def test_a_secret_is_not_stored(family: Family) -> None:
    mouth = _Mouth()
    tick(
        family.db,
        family.settings,
        _Hearing([f"the key is aws_access_key_id = {FAKE_KEY}"]),
        mouth,
        EarState(),
        NOW,
    )
    assert mouth.said == ["I won't repeat that."]
    assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0
    assert family.db.execute("SELECT 1 FROM ledger WHERE action = 'omerta_finding'").fetchone()


def test_the_family_tick_does_not_see_an_audience_question(family: Family) -> None:
    assert "search_notebook" not in BY_NAME
    assert "recall" in audience_tools()
    assert set(NOTEBOOK).isdisjoint(audience_tools())
    enqueue(family.db, "remember the coffee")
    ctx = UnderbossContext(family.db, family.settings, wire_registry(), "h-x", Budget(5, 1000, 60))
    text = brief(ctx)
    assert "remember the coffee" not in text


def test_the_notebook_stays_out_of_the_family_dossier(family: Family) -> None:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    qid = enqueue(family.db, "Remember that I take my coffee black")
    ctx = UnderbossContext(family.db, family.settings, wire_registry(), hit_id, Budget(5, 1000, 60))
    from borgata.audience.turn.tools import UpdatePage, update_notebook

    update_notebook(
        ctx,
        UpdatePage(
            page="don",
            content="Don takes his coffee black.\n",
            sources=["don"],
            kind="note",
            summary="how Don takes coffee",
        ),
    )
    run_turn(
        family.db,
        family.settings,
        wire_registry(),
        hit_id,
        model=Script(
            call(
                "answer_audience",
                question_id=qid,
                text="I'll remember: coffee, black.",
                spoken="Black coffee. I'll remember.",
                follow="low",
            ),
            call("end_tick", summary="remembered"),
        ),
    )
    row = family.db.execute("SELECT spoken, status FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["status"] == "answered" and row["spoken"] == "Black coffee. I'll remember."
    ctx = UnderbossContext(family.db, family.settings, wire_registry(), hit_id, Budget(5, 1000, 60))
    from borgata.audience.turn.tools import search_notebook
    from borgata.underboss.agent.tools import search_dossier

    assert "coffee" not in search_dossier(ctx, Query(query="coffee"))
    assert "coffee" in search_notebook(ctx, Query(query="coffee"))
    notebook = family.settings.dossiers_root / "notebook" / "wiki" / "don.md"
    family_page = family.settings.dossiers_root / "underboss" / "wiki"
    assert notebook.is_file()
    assert "coffee" not in "\n".join(p.read_text() for p in family_page.glob("*.md"))


def test_a_turn_that_never_answers_still_speaks(family: Family) -> None:
    from borgata.audience.turn.shell import _wrap_up

    qid = enqueue(family.db, "what movies are playing")
    ctx = UnderbossContext(family.db, family.settings, wire_registry(), "h-x", Budget(6, 1000, 60))
    ctx.budget.used_steps = 6
    _wrap_up(ctx, {"end_summary": "stopped: step budget (6) used up", "mode": "agent"})
    row = family.db.execute("SELECT status, spoken FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["status"] == "answered"
    assert row["spoken"] == "I don't have a clean answer yet."


def test_the_engine_spawns_an_audience_turn_without_resetting_the_schedule(family: Family) -> None:
    family.settings.wire.channels = ["imessage"]
    family.settings.wire.imessage_to = "+10000000000"
    enqueue(family.db, "what's going on")
    audience: list[str] = []
    boss: list[str] = []
    engine = Engine(
        family.settings,
        wire_registry(),
        spawn=lambda _s, _h: 0,
        spawn_tick=lambda _s, _h: 0,
        spawn_boss=lambda _s, _h: boss.append(_h) or 0,
        spawn_audience=lambda _s, _h: audience.append(_h) or 0,
        clock=lambda: NOW,
    )
    engine._reconcile = lambda *_a: None  # type: ignore[method-assign]
    report = engine.tick(family.db)
    assert report.audience == audience and audience and boss == []
    assert family_db.get(family.db, "underboss_last_tick") is None
    assert family.db.execute("SELECT 1 FROM ledger WHERE action = 'audience_woken'").fetchone()
    assert family.db.execute("SELECT 1 FROM ledger WHERE action = 'audience_heard'").fetchone()


def test_the_ear_tells_the_books_when_it_is_thinking(family: Family) -> None:
    tick(family.db, family.settings, _Hearing(["what's blocked"]), _Mouth(), EarState(), NOW)
    raw = family_db.get_json(family.db, "audience_ear")
    assert raw is not None and raw["phase"] == "thinking"


def test_the_books_follow_the_ear(family: Family) -> None:
    from borgata.books.queries import audience_presence

    assert audience_presence(family.db, NOW).phase == "quiet"
    family_db.put_json(family.db, "audience_ear", {"phase": "listening", "at": NOW.isoformat()})
    assert audience_presence(family.db, NOW).line == "Listening."
    family_db.put_json(family.db, "audience_ear", {"phase": "follow", "at": NOW.isoformat()})
    shown = audience_presence(family.db, NOW)
    assert shown.phase == "listening" and shown.line == "Listening."
    assert audience_presence(family.db, NOW + timedelta(seconds=30)).phase == "quiet"
    family_db.put_json(family.db, "audience_ear", {"phase": "hearing", "at": NOW.isoformat()})
    assert audience_presence(family.db, NOW + timedelta(seconds=30)).line == "Heard you."
    family_db.put_json(
        family.db,
        "audience_ear",
        {"phase": "listening", "at": datetime.now(UTC).isoformat()},
    )
    page = _client(family).get("/fragments/audience").text
    assert 'data-phase="listening"' in page and "Listening." in page


def test_the_ring_moves_when_speech_starts() -> None:
    order: list[str] = []
    loud = struct.pack("<8h", *([4000] * 8))
    quiet = struct.pack("<8h", *([0] * 8))
    blocks = [loud, quiet]

    def read() -> bytes | None:
        return blocks.pop(0) if blocks else None

    hearing = PipelineHearing(
        read,
        lambda _pcm, _rate: order.append("words") or "hey jimmy",
        name="Jimmy",
        sample_rate=16000,
        threshold=500,
        silence_blocks=1,
        idle_blocks=3,
        max_blocks=10,
    )
    hearing.on_speech = lambda: order.append("ring")
    assert hearing.listen(addressed=False) == "hey jimmy"
    assert order == ["ring", "words"]


class _Boom:
    on_speech: object = None

    def listen(self, *, addressed: bool) -> str | None:
        raise RuntimeError("speech model failed")


def test_a_failed_ear_shows_on_the_books(family: Family) -> None:
    run(
        family.settings,
        hearing=_Boom(),
        mouth=_Mouth(),
        ticks=1,
        sleep=lambda _s: None,
        clock=lambda: NOW,
    )
    raw = family_db.get_json(family.db, "audience_ear")
    assert raw is not None and raw["phase"] == "trouble"
    from borgata.books.queries import audience_presence

    assert "Speech recognition failed" in audience_presence(family.db, NOW).line


def test_home_calls_him_jimmy_and_mute_closes_the_mic(family: Family) -> None:
    client = _client(family)
    page = client.get("/").text
    assert "Ask Jimmy" in page and "Waiting for the Underboss" not in page
    res = client.post(
        "/family/audience",
        data={"muted": "1"},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert "The mic is muted" in client.get("/").text
    assert family_db.get(family.db, "audience_muted") == "1"


def test_the_ear_does_not_import_the_turn_or_a_language_model() -> None:
    seen = set(transitive_imports(PKG / "audience" / "ear" / "loop.py", SRC))
    assert "borgata.audience.turn" not in seen
    assert "borgata.audience.turn.runner" not in seen
    for name in seen:
        assert not name.startswith(("langchain", "langgraph", "ollama", "anthropic"))
    engine = set(transitive_imports(PKG / "underboss" / "engine" / "loop.py", SRC))
    assert "borgata.audience.turn" not in engine
    assert "borgata.audience.turn.runner" not in engine


def test_spoken_answer_is_capped(family: Family) -> None:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    qid = enqueue(family.db, "talk")
    model = Script(
        call("answer_audience", question_id=qid, text="ok", spoken="x" * (GUARD_CAP + 1)),
        call("end_tick", summary="s"),
    )
    run_turn(family.db, family.settings, wire_registry(), hit_id, model=model)
    from langchain_core.messages import ToolMessage

    results = [str(m.content) for m in model.seen[-1] if isinstance(m, ToolMessage)]
    assert results and "bad arguments" in results[0]
    row = family.db.execute("SELECT status, spoken FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["status"] == "answered"
    assert row["spoken"] == "I don't have a clean answer yet."


def test_an_answer_ends_the_turn_without_another_model_call(family: Family) -> None:
    """J-007: a successful answer_audience ends the turn in code; the model is not called again."""
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    qid = enqueue(family.db, "what time is it")
    model = Script(
        call(
            "answer_audience",
            question_id=qid,
            text="It is half past five.",
            spoken="It's half past five.",
            follow="low",
        ),
        call("end_tick", summary="answered"),
    )
    run_turn(family.db, family.settings, wire_registry(), hit_id, model=model)
    row = family.db.execute("SELECT status FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["status"] == "answered"
    # the answer is the one model call; the trailing end_tick is never consumed
    assert len(model.seen) == 1
    actions = [r["action"] for r in family.db.execute("SELECT action FROM ledger").fetchall()]
    assert "tool:end_tick" not in actions
    assert "question_answered" in actions


def test_a_tool_then_an_answer_ends_the_turn(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    """J-007: searching first does not matter; the answer, not a later end_tick, closes the turn."""
    monkeypatch.setattr("borgata.audience.memory.recall", lambda _settings, _query: "")
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    qid = enqueue(family.db, "do you know how I take coffee")
    model = Script(
        call("recall", query="coffee"),
        call(
            "answer_audience",
            question_id=qid,
            text="Black, one sugar.",
            spoken="Black with a sugar.",
            follow="low",
        ),
        call("end_tick", summary="answered"),
    )
    run_turn(family.db, family.settings, wire_registry(), hit_id, model=model)
    row = family.db.execute("SELECT status FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["status"] == "answered"
    # recall, then the answer; the trailing end_tick is never consumed
    assert len(model.seen) == 2
    actions = [r["action"] for r in family.db.execute("SELECT action FROM ledger").fetchall()]
    assert "tool:end_tick" not in actions


def test_a_turn_that_never_answers_falls_back(family: Family) -> None:
    """J-007: the model never answers, so the shell drops to the template fallback unchanged."""
    from langchain_core.messages import AIMessage

    from borgata.audience.turn.shell import SPOKEN_FALLBACK

    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    qid = enqueue(family.db, "what movies are playing near me")
    # two turns without a tool call: the shell switches to the fallback (D-054's template path).
    model = Script(AIMessage(""), AIMessage(""))
    run_turn(family.db, family.settings, wire_registry(), hit_id, model=model)
    row = family.db.execute("SELECT status, spoken FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["status"] == "answered"
    assert row["spoken"] == SPOKEN_FALLBACK


def test_parakeet_and_kokoro_import() -> None:
    pytest.importorskip("silicon_asr")
    pytest.importorskip("kokoro_mlx")
    from borgata.audience.ear.speech import require_speech

    require_speech()


test_parakeet_and_kokoro_import = pytest.mark.live(test_parakeet_and_kokoro_import)
