"""Jimmy (docs/jimmy/README.md): memory in two layers, the traced flow, the engine switch."""

from __future__ import annotations

import json
import struct
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from borgata import observe
from borgata.audience import backends, digest, memory, monitor
from borgata.audience.ear.front import decide, must_go_to_qwen
from borgata.audience.ear.hearing import PipelineHearing
from borgata.audience.ear.lfm import parse_calls
from borgata.audience.ear.loop import EarState, enqueue, tick
from borgata.books.app import create_app
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db.tx import transaction
from tests.conftest import Family
from tests.vetting_fixtures import FAKE_KEY

BASE = "http://127.0.0.1:8765"


class _Mouth:
    backend = "kokoro"

    def __init__(self) -> None:
        self.said: list[str] = []

    def speak(self, text: str) -> None:
        self.said.append(text)


def _hearing(text: str, *, backend: str = "parakeet") -> PipelineHearing:
    blocks = [struct.pack("<8h", *([4000] * 8))] * 3 + [struct.pack("<8h", *([0] * 8))] * 2

    def read() -> bytes | None:
        return blocks.pop(0) if blocks else None

    return PipelineHearing(
        read,
        lambda _pcm, _rate: text,
        name="Jimmy",
        sample_rate=16000,
        threshold=500,
        silence_blocks=2,
        idle_blocks=4,
        max_blocks=20,
        backend=backend,
    )


def _answered(family: Family, question: str, answer: str, at: datetime, **extra: str) -> str:
    qid = enqueue(family.db, question)
    with transaction(family.db):
        family.db.execute(
            "UPDATE questions SET status = 'answered', answer = ?, spoken = ?, answered_at = ?, "
            "answered_by = 'underboss_agent' WHERE id = ?",
            (answer, answer, at.strftime("%Y-%m-%dT%H:%M:%S.000Z"), qid),
        )
        for key, value in extra.items():
            family.db.execute(f"UPDATE questions SET {key} = ? WHERE id = ?", (value, qid))
    return qid


def _spans(family: Family) -> list[dict[str, object]]:
    path = observe.trace_file(family.settings.data_dir)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


# --------------------------------------------------------------------------- short memory


def test_the_session_is_todays_exchanges_only(family: Family) -> None:
    now = datetime.now(UTC)
    _answered(family, "what did I eat yesterday", "pasta", now - timedelta(days=2))
    _answered(family, "call Priya at four", "Noted, four o'clock.", now)
    text = memory.session(family.db, now)
    assert "call Priya at four" in text and "Noted, four o'clock." in text
    assert "pasta" not in text


def test_what_he_knows_reads_the_digest_pages_character_first() -> None:
    pages = {
        "jimmy/character": "---\nkind: character\n---\n# How to be with Don\n\nKeep it short.\n",
        "jimmy/people": "# People\n\n- **Priya** (colleague)\n",
    }
    text = memory.known(pages.get)
    assert text.index("Keep it short.") < text.index("Priya")
    assert "kind: character" not in text


def test_the_ear_no_longer_writes_memory_mid_conversation(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory, "remember_day", lambda *_a: pytest.fail("wrote during the day"))
    now = datetime.now(UTC)
    for n in range(4):
        _answered(family, f"question {n}", "yes", now - timedelta(minutes=20 + n))
    mouth, state = _Mouth(), EarState()
    tick(family.db, family.settings, _hearing("hey jimmy what's blocked"), mouth, state, now)
    assert state.waiting is not None


# ----------------------------------------------------------------------- nightly digest

GOOD = {
    "day": "Don spent the day on the Borgata voice tab and called Priya twice.",
    "morning": "Ask whether Priya sent the deck.",
    "character": "He likes answers short and dry. Skip the pleasantries.",
    "profile": ["Takes his coffee black."],
    "patterns": ["Asks for status first thing."],
    "ongoing": ["Jimmy tab: in review."],
    "people": [
        {
            "name": "Priya",
            "relation": "colleague",
            "how_don_talks": "direct, friendly",
            "notes": "owns the deck",
        }
    ],
}


def test_the_digest_reads_the_whole_day_and_writes_the_profile(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[str] = []
    monkeypatch.setattr(memory, "remember_day", lambda _s, text: kept.append(text) or True)
    now = datetime.now(UTC)
    for n in range(5):
        _answered(family, f"tell Priya about part {n}", "Will do.", now + timedelta(seconds=n))
    prompts: list[str] = []

    def ask(system: str, prompt: str) -> str:
        prompts.append(prompt)
        return "Here you go:\n" + json.dumps(GOOD)

    result = digest.run_digest(family.db, family.settings, ask=ask, sleep=lambda _s: None)
    assert result.exchanges == 5 and result.mode == "model" and result.cognee
    assert len(prompts) == 1 and all(f"part {n}" in prompts[0] for n in range(5))
    wiki = family.settings.dossiers_root / "notebook" / "wiki"
    assert "short and dry" in (wiki / "jimmy" / "character.md").read_text()
    assert "Priya" in (wiki / "jimmy" / "people.md").read_text()
    assert "the deck" in (wiki / "jimmy" / "morning.md").read_text()
    assert len(kept) == 1 and "part 4" in kept[0]
    family_page = family.settings.dossiers_root / "underboss" / "wiki"
    assert not family_page.exists() or "Priya" not in "".join(
        p.read_text() for p in family_page.rglob("*.md")
    )
    again = digest.run_digest(family.db, family.settings, ask=ask, sleep=lambda _s: None)
    assert again.mode == "nothing" and len(prompts) == 1


def test_a_bad_reply_gets_one_retry_then_the_fallback(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory, "remember_day", lambda *_a: False)
    _answered(family, "what's up", "Not much.", datetime.now(UTC))
    replies = iter(["not json", '{"day": 5}'])
    result = digest.run_digest(
        family.db, family.settings, ask=lambda _s, _p: next(replies), sleep=lambda _s: None
    )
    assert result.mode == "fallback"
    assert result.pages and all(page.startswith("day/") for page in result.pages)
    assert family_db.get_json(family.db, digest.LAST)["mode"] == "fallback"  # type: ignore[index]


def test_a_secret_in_the_digest_is_not_written(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory, "remember_day", lambda *_a: False)
    _answered(family, "hi", "Hi.", datetime.now(UTC))
    leaky = {**GOOD, "profile": [f"aws_access_key_id = {FAKE_KEY}"]}
    result = digest.run_digest(
        family.db, family.settings, ask=lambda _s, _p: json.dumps(leaky), sleep=lambda _s: None
    )
    assert "jimmy/profile" not in result.pages and "jimmy/character" in result.pages
    wiki = family.settings.dossiers_root / "notebook" / "wiki"
    assert FAKE_KEY not in "".join(p.read_text() for p in wiki.rglob("*.md"))


def test_the_digest_waits_for_a_running_agent_tick(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory, "remember_day", lambda *_a: False)
    _answered(family, "hi", "Hi.", datetime.now(UTC))
    with transaction(family.db):
        hit = hits_repo.create(
            family.db, role="underboss", model="q", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit)
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        with transaction(family.db):
            hits_repo.finish(family.db, hit, status="succeeded", exit_reason="done")

    digest.run_digest(family.db, family.settings, fallback=True, sleep=sleep)
    assert waited == [30]


# ------------------------------------------------------------------------ traced flow


def test_each_stage_is_timed_and_tagged_with_the_question(family: Family) -> None:
    observe.configure(family.settings.data_dir)
    state = EarState()
    tick(family.db, family.settings, _hearing("hey jimmy what's blocked"), _Mouth(), state, NOW())
    qid = state.waiting
    names = {
        str(s["name"]): s
        for s in _spans(family)
        if s["attributes"].get("borgata.question") == qid  # type: ignore[union-attr]
    }
    assert {"ear.wake", "ear.capture", "ear.stt"} <= set(names)
    assert names["ear.stt"]["attributes"]["borgata.ear.backend"] == "parakeet"  # type: ignore[index]
    assert float(names["ear.capture"]["duration_ms"]) > 0  # type: ignore[arg-type]
    assert "blocked" not in observe.trace_file(family.settings.data_dir).read_text()


def test_overheard_speech_is_counted_not_kept(family: Family) -> None:
    observe.configure(family.settings.data_dir)
    tick(family.db, family.settings, _hearing("the weather is nice"), _Mouth(), EarState(), NOW())
    text = observe.trace_file(family.settings.data_dir).read_text()
    assert "ear.dropped" in text and "weather" not in text
    assert family.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0


def test_the_tab_rebuilds_a_turn_from_both_traces(family: Family) -> None:
    observe.configure(family.settings.data_dir)
    state = EarState()
    mouth = _Mouth()
    tick(family.db, family.settings, _hearing("hey jimmy what's blocked"), mouth, state, NOW())
    qid = state.waiting
    assert qid is not None
    with transaction(family.db):
        hit = hits_repo.create(
            family.db,
            role="underboss",
            model="qwen3.8:27b",
            racket_id=None,
            job_id=None,
            crew="local",
        )
        hits_repo.claim_start(family.db, hit)
        family.db.execute("UPDATE questions SET hit_id = ? WHERE id = ?", (hit, qid))
    observe.bind(hit_id=hit, role="audience", route="local", model="qwen3.8:27b", provider="o")
    observe.record("chat", 1200, **{"gen_ai.usage.input_tokens": 900})
    observe.record("execute_tool", 340, **{"gen_ai.tool.name": "web_search"})
    observe.record("execute_tool", 2, **{"gen_ai.tool.name": "answer_audience"})
    with transaction(family.db):
        family.db.execute(
            "UPDATE questions SET status = 'answered', spoken = 'Two.', answer = 'Two.', "
            "answered_at = ? WHERE id = ?",
            (datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", qid),
        )
    tick(family.db, family.settings, _hearing(""), mouth, state, NOW())
    assert mouth.said[-1] == "Two."
    spans = monitor.read_spans(observe.trace_file(family.settings.data_dir))
    turn = monitor.recent_turns(family.db, family.settings, spans)[0]
    keys = [s.key for s in turn.stages]
    assert keys == ["wake", "you", "ear", "queue", "brain", "handoff", "mouth"]
    assert [t.name for t in turn.tools] == ["web_search"]
    assert turn.model_calls == 1 and turn.tokens_in == 900
    assert turn.ear == "parakeet" and turn.mouth == "kokoro" and turn.brain == "qwen3.8:27b"
    assert turn.to_voice_ms is not None
    rows = monitor.compare([turn])
    assert {(c.stage, c.backend) for c in rows} >= {("ear", "parakeet"), ("mouth", "kokoro")}


def test_the_turn_runner_claims_its_question(family: Family) -> None:
    from borgata.audience.turn.runner import _claim_question

    qid = enqueue(family.db, "what's blocked")
    _claim_question(family.db, "h-abc")
    row = family.db.execute("SELECT hit_id FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["hit_id"] == "h-abc"


# ------------------------------------------------------------------- front of house


def test_work_memory_and_the_world_always_go_to_qwen() -> None:
    for question in (
        "what's blocked",
        "what's blocked on the racket",
        "how's the work going",
        "remember that I parked on level 3",
        "what's the weather",
        "who did I talk to yesterday",
        "what time is it",
        "did I tell you about Sarah",
        "how many emails do I have",
        "check my gmail",
        "check my outlook",
        "anything new on teams",
        "x" * 300,
    ):
        assert must_go_to_qwen(question), question
    for small_talk in (
        "thanks, that's great",
        "who are you",
        "what's your name",
        "how are you",
        "good morning Jimmy",
        "how was your day",
        "tell me a joke",
        "what can you do",
    ):
        assert not must_go_to_qwen(small_talk), small_talk


def test_the_front_asks_lfm_only_when_the_rule_allows() -> None:
    asked: list[str] = []

    def ask(text: str) -> tuple[str, str]:
        asked.append(text)
        return "answer", "Anytime, boss."

    assert decide("what's blocked", ask, cap=1600).kind == "escalate" and asked == []
    reply = decide("thanks Jimmy", ask, cap=1600)
    assert reply.kind == "answer" and reply.text == "Anytime, boss."
    assert decide("thanks", lambda _t: ("escalate", "thanks"), cap=1600).kind == "escalate"
    assert decide("thanks", lambda _t: 1 / 0, cap=1600).reason == "error"  # type: ignore[arg-type,return-value]
    alone = decide("what's blocked", ask, cap=1600, rule=False)
    assert alone.kind == "answer" and asked == ["thanks Jimmy", "what's blocked"]


def test_small_talk_answered_in_front_is_ledgered_and_spoken(family: Family) -> None:
    mouth, state = _Mouth(), EarState()
    front = lambda _t: ("answer", "Doing fine, boss.")  # noqa: E731
    tick(family.db, family.settings, _hearing("hey jimmy thanks"), mouth, state, NOW(), front=front)
    row = family.db.execute("SELECT * FROM questions").fetchone()
    assert row["answered_by"] == "lfm" and row["status"] == "answered"
    assert not family.db.execute("SELECT 1 FROM whispers WHERE type = 'audience'").fetchone()
    assert family.db.execute(
        "SELECT 1 FROM ledger WHERE action = 'audience_answered_by_lfm'"
    ).fetchone()
    tick(family.db, family.settings, _hearing(""), mouth, state, NOW())
    assert mouth.said == ["Doing fine, boss."]


def test_a_front_answer_with_a_secret_goes_to_qwen_instead(family: Family) -> None:
    state = EarState()
    front = lambda _t: ("answer", f"aws_access_key_id = {FAKE_KEY}")  # noqa: E731
    tick(
        family.db,
        family.settings,
        _hearing("hey jimmy thanks"),
        _Mouth(),
        state,
        NOW(),
        front=front,
    )
    row = family.db.execute("SELECT answered_by, status FROM questions").fetchone()
    assert row["status"] == "open" and row["answered_by"] is None


def test_his_voice_plays_faster_than_the_model_wrote_it() -> None:
    np = pytest.importorskip("numpy")  # the voice extra

    from borgata.audience.ear.lfm import quicker

    tone = np.sin(np.linspace(0, 80, 12_000, dtype=np.float32))
    assert len(quicker(tone, 1.4)) < len(tone) * 0.8


def test_lfm_tool_calls_parse() -> None:
    text = (
        "<tool_call>\n<function=ask_jimmy>\n<parameter=question>\nwhat's blocked\n"
        "</parameter>\n</function>\n</tool_call>"
    )
    assert parse_calls(text) == [("ask_jimmy", {"question": "what's blocked"})]
    assert parse_calls("Just a plain answer.") == []


# ------------------------------------------------------------------- engine switch


def test_the_tab_choice_beats_the_config(family: Family) -> None:
    assert backends.chosen(family.db, family.settings) == backends.Backends(
        "parakeet", "kokoro", "qwen"
    )
    backends.choose(family.db, ear="lfm", mouth="kokoro", brain="lfm")
    assert backends.chosen(family.db, family.settings).ear == "lfm"
    assert family.db.execute("SELECT 1 FROM ledger WHERE action = 'jimmy_backends'").fetchone()
    with pytest.raises(backends.BackendError):
        backends.choose(family.db, ear="whisper", mouth="kokoro", brain="qwen")


def test_a_missing_lfm_falls_back_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from borgata.audience.ear import lfm, speech
    from borgata.config import Settings

    def missing() -> None:
        raise lfm.LfmUnavailable("no torch")

    monkeypatch.setattr(lfm, "require", missing)
    settings = Settings()
    _fn, label = speech.transcriber(settings, "lfm")
    assert label == "parakeet"
    assert speech.make_mouth(settings, "lfm").backend == "kokoro"  # type: ignore[attr-defined]


def test_a_chosen_but_missing_lfm_shows_who_is_standing_in(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(monitor, "lfm_ready", lambda: False)
    want = backends.Backends(ear="lfm", mouth="lfm", brain="lfm")
    notes = {(e.part, e.name.split(" ")[0]): e.note for e in monitor.engines(family.settings, want)}
    assert notes[("Ear", "LFM3-Omni-2B")] == "chosen · not installed"
    assert notes[("Ear", "Parakeet")] in ("in use · standing in", "")
    assert "in use" not in notes[("Brain", "LFM")]
    assert notes[("Brain", family.settings.crews.local.model)] == "in use · standing in"
    assert monitor.lfm_missing(want)
    monkeypatch.setattr(monitor, "lfm_ready", lambda: True)
    assert not monitor.lfm_missing(want)


# ------------------------------------------------------------------------ the tab


def test_the_jimmy_tab_shows_the_flow_memory_and_setup(family: Family) -> None:
    client = TestClient(create_app(family.settings), base_url=BASE)
    _answered(family, "what's blocked", "Two jobs.", datetime.now(UTC))
    page = client.get("/jimmy")
    assert page.status_code == 200
    for text in (
        "The flow",
        "What Jimmy knows",
        "Setup",
        "Compare engines",
        "what&#39;s blocked",
        "LFM, then Qwen",
        "Qwen plans before it talks",
        'value="lfm_only"',
    ):
        assert text in page.text
    assert page.text.count('name="brain"') == 3
    assert 'href="/jimmy"' in client.get("/").text
    assert client.get("/fragments/jimmy").status_code == 200
    res = client.post(
        "/jimmy/setup",
        data={"ear": "lfm", "mouth": "kokoro", "brain": "qwen"},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert res.status_code == 303 and res.headers["location"].startswith("/jimmy")
    assert family_db.get(family.db, "jimmy_ear") == "lfm"
    bad = client.post(
        "/jimmy/setup",
        data={"ear": "x", "mouth": "kokoro", "brain": "qwen"},
        headers={"origin": BASE},
    )
    assert bad.status_code == 400


def test_mute_from_the_jimmy_tab_comes_back_to_it(family: Family) -> None:
    client = TestClient(create_app(family.settings), base_url=BASE)
    res = client.post(
        "/family/audience",
        data={"muted": "1", "next": "/jimmy"},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert res.headers["location"] == "/jimmy"
    res = client.post(
        "/family/audience",
        data={"muted": "0", "next": "https://evil.test"},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert res.headers["location"] == "/"


def test_mute_from_htmx_swaps_the_pill_not_the_page(family: Family) -> None:
    client = TestClient(create_app(family.settings), base_url=BASE)
    res = client.post(
        "/family/audience",
        data={"muted": "1", "next": "/jimmy"},
        headers={"origin": BASE, "HX-Request": "true"},
    )
    assert res.status_code == 200
    assert 'id="ear-live"' in res.text and "The mic is muted." in res.text
    assert 'aria-pressed="true"' in res.text and 'class="mic-btn off"' in res.text
    assert "<html" not in res.text.lower()
    assert family_db.get(family.db, "audience_muted") == "1"


def test_the_tab_and_the_digest_import_no_model_at_load() -> None:
    code = (
        "import sys, borgata.audience.monitor, borgata.audience.digest\n"
        "import borgata.books.routes.jimmy\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "('langchain', 'langchain_core', 'langgraph', 'ollama', 'langchain_ollama', 'torch',"
        " 'transformers', 'cognee')]\n"
        "print(','.join(bad))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def NOW() -> datetime:  # noqa: N802
    return datetime.now(UTC)
