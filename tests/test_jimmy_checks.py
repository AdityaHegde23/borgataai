"""J-008: code checks on Jimmy's replies. Cases are real exchanges from the Audience history."""

from __future__ import annotations

import pytest
from langchain_core.messages import ToolMessage

from borgata.audience import checks
from borgata.audience.ear.front import decide
from borgata.audience.ear.loop import enqueue
from borgata.audience.turn.runner import run_turn
from borgata.db import hits as hits_repo
from borgata.db.tx import transaction
from tests.conftest import Family
from tests.fakes import Script, call, wire_registry


@pytest.mark.parametrize(
    ("question", "reply", "problem"),
    [
        ("Basically, hi Jimmy.", "Don: Hi Jimmy.", "label"),
        ("which was first, the chicken?", "Jimmy: The chicken was first.", "label"),
        ("Okay, that should be good. Bye.", "Bye, Jimmy.", "misnamed"),
        ("I said I'm good.", "Glad to hear it, Jimmy. Let me know.", "misnamed"),
        (
            "I mean, I was asking, why do you think chicken come first, not egg?",
            "Why do you think chicken comes first, not egg?",
            "echo",
        ),
        ("Are you able to hear it or not?", "I can hear you, Don.", None),
        ("Can you, can you speak faster?", "Sure, I'll speak faster. What's up?", None),
        ("Who are you?", "I'm Jimmy, your right hand.", None),
    ],
)
def test_front_reply_problems(question: str, reply: str, problem: str | None) -> None:
    assert checks.front_reply_problem(question, reply) == problem


@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("Don has a friend with him and wants a plain explanation of the app.", True),
        ("Don is confirming the architecture: everything runs locally.", True),
        ("Don said he's good and needs nothing else. Closing the exchange.", True),
        ("Book recommendation for Don. He's in a reflective mood.", True),
        ("He's explaining it to a friend. I should affirm that understanding.", True),
        ("Don, nothing's on the board right now.", False),
        ("It's a system that runs your projects with local models.", False),
    ],
)
def test_answers_that_narrate_about_don(text: str, bad: bool) -> None:
    assert (checks.answer_problem(text) is not None) is bad


def test_write_claims_and_live_facts() -> None:
    assert checks.claims_write("Got it. 11am meeting tomorrow, noted.")
    assert checks.claims_write("I've added it to your calendar.")
    assert not checks.claims_write("I can't save reminders yet.")
    assert checks.needs_live_facts("Okay, okay, how's the weather today?")
    assert checks.needs_live_facts("Let's see if it knows about the stock market")
    assert not checks.needs_live_facts("Tell me a quick joke.")


def _lfm(reply: str):  # noqa: ANN202
    calls: list[str] = []

    def ask(question: str) -> tuple[str, str]:
        calls.append(question)
        return "answer", reply

    return ask, calls


def test_lfm_only_still_hands_live_facts_to_qwen() -> None:
    ask, calls = _lfm("The weather today is clear and sunny in Las Vegas.")
    out = decide("How's the weather today?", ask, cap=60, rule=False)
    assert (out.kind, out.reason) == ("escalate", "live") and calls == []


def test_a_bad_lfm_reply_goes_to_qwen() -> None:
    ask, _ = _lfm("Don: Oh my god.")
    assert decide("Oh my god.", ask, cap=60, rule=False).reason == "label"
    ask, _ = _lfm("Hey, good to hear you.")
    assert decide("Hey Jimmy.", ask, cap=60, rule=False).kind == "answer"


def _hit(family: Family) -> str:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    return hit_id


def _refusals(model: Script) -> list[str]:
    return [
        str(m.content)
        for seen in model.seen
        for m in seen
        if isinstance(m, ToolMessage) and "refused" in str(m.content)
    ]


def test_a_narrated_answer_is_refused_then_the_real_one_lands(family: Family) -> None:
    hit_id = _hit(family)
    qid = enqueue(family.db, "do you have a book recommendation?")
    model = Script(
        call(
            "answer_audience",
            question_id=qid,
            text="Book recommendation for Don. I'll suggest something grounded.",
            spoken="Book recommendation for Don.",
        ),
        call(
            "answer_audience",
            question_id=qid,
            text="Try Stoner by John Williams.",
            spoken="Try Stoner, by John Williams. Quiet and honest.",
        ),
    )
    run_turn(family.db, family.settings, wire_registry(), hit_id, model=model)
    assert any("not notes about him" in r for r in _refusals(model))
    row = family.db.execute("SELECT spoken FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["spoken"].startswith("Try Stoner")


def test_saying_noted_without_a_write_is_refused(family: Family) -> None:
    hit_id = _hit(family)
    qid = enqueue(family.db, "add a reminder tomorrow, 11am meeting")
    model = Script(
        call(
            "answer_audience",
            question_id=qid,
            text="Done. I've noted: Reminder, 11am meeting tomorrow.",
            spoken="Got it. 11am meeting tomorrow, noted.",
        ),
        call(
            "answer_audience",
            question_id=qid,
            text="I can't set reminders: no calendar is connected.",
            spoken="I can't set that one, Don. No calendar is connected yet.",
        ),
    )
    run_turn(family.db, family.settings, wire_registry(), hit_id, model=model)
    assert any("calendar_add" in r for r in _refusals(model))
    row = family.db.execute("SELECT spoken FROM questions WHERE id = ?", (qid,)).fetchone()
    assert row["spoken"].startswith("I can't set that one")
