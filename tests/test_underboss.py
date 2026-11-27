"""Phase 6 acceptance: P1 rules through the engine and the Wire, the Underboss agent, the
Lookout, and orders that reach the right Consigliere only."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from borgata import bank
from borgata.agentshell import Budget
from borgata.consigliere import muster
from borgata.consigliere.context import TickContext
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db import ledger
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.recruiter import enlist, survey
from borgata.underboss.agent.runner import run_tick as underboss_tick
from borgata.underboss.engine.loop import Engine, retry_wait
from tests.conftest import Family, MakeRepo
from tests.fakes import FakeChannel, Script, call, wire_registry

REG = wire_registry()


@pytest.fixture(autouse=True)
def _reset() -> None:
    FakeChannel.sent.clear()
    FakeChannel.works = True


def _engine(family: Family, now: datetime | None = None) -> Engine:
    family.settings.wire.channels = ["imessage"]
    family.settings.wire.imessage_to = "+10000000000"
    engine = Engine(
        family.settings,
        REG,
        spawn=lambda s, h: 0,
        spawn_tick=lambda s, h: 0,
        spawn_boss=lambda s, h: 0,
        clock=(lambda: now) if now else (lambda: datetime.now(UTC)),
    )
    engine._reconcile = lambda *a: None  # type: ignore[method-assign]
    return engine


def _p1_racket(family: Family) -> None:
    family.db.execute("UPDATE rackets SET priority = 'P1'")


def _tick_twice(family: Family) -> None:
    """Fire, then (after the wording window) send."""
    now = datetime.now(UTC)
    _engine(family, now).tick(family.db)
    _engine(family, now + timedelta(seconds=31)).tick(family.db)


# ------------------------------------------------------------------ each P1 rule


def _sitdown_open_5h(family: Family) -> None:
    _p1_racket(family)
    old = (datetime.now(UTC) - timedelta(hours=5)).isoformat().replace("+00:00", "Z")
    family.db.execute(
        "INSERT INTO sitdowns (id, racket_id, thread_id, question, created_at) "
        "VALUES ('s-1', 'demo', 'demo', 'secret question?', ?)",
        (old,),
    )


def _critical_failed_on_claude(family: Family) -> None:
    job = family.job(critical=True)
    family.db.execute("UPDATE jobs SET status='blocked', crew_used='claude' WHERE id=?", (job.id,))


def _forbidden(family: Family) -> None:
    with transaction(family.db):
        ledger.write(family.db, "consigliere:demo", "forbidden_action", racket_id="demo")


def _omerta(family: Family) -> None:
    with transaction(family.db):
        ledger.write(family.db, "consigliere:demo", "omerta_finding", racket_id="demo")


def _bank_closed_with_p1_work(family: Family) -> None:
    _p1_racket(family)
    family.job()
    with transaction(family.db):
        bank.close(family.db, by="underboss", reason="weekly limit")


def _deadline_at_risk(family: Family) -> None:
    _p1_racket(family)
    tomorrow = (datetime.now(UTC) + timedelta(hours=20)).date().isoformat()
    family.db.execute("UPDATE rackets SET deadline = ?", (tomorrow,))
    family.job()


@pytest.mark.parametrize(
    ("setup", "rule"),
    [
        (_sitdown_open_5h, "sitdown"),
        (_critical_failed_on_claude, "critical_job"),
        (_forbidden, "forbidden_action"),
        (_omerta, "omerta"),
        (_bank_closed_with_p1_work, "bank_closed"),
        (_deadline_at_risk, "deadline"),
    ],
)
def test_each_p1_rule_fires_with_the_agent_down(family: Family, setup: Any, rule: str) -> None:
    """No agent ever words these (it's down): the template goes out after the window."""
    setup(family)
    now = datetime.now(UTC)
    first = _engine(family, now).tick(family.db)
    assert first.p1 == []  # waiting for words
    pending = family.db.execute("SELECT value FROM family WHERE key LIKE 'p1_pending:%'").fetchall()
    assert any(json.loads(r["value"])["rule"] == rule for r in pending)
    second = _engine(family, now + timedelta(seconds=31)).tick(family.db)
    assert any(s.endswith(":sent") for s in second.p1)
    assert FakeChannel.sent and all("secret question" not in m for m in FakeChannel.sent)
    wires = family.db.execute("SELECT level, status FROM wires WHERE level = 'P1'").fetchall()
    assert [(w["level"], w["status"]) for w in wires].count(("P1", "sent")) >= 1


def test_duplicates_are_suppressed(family: Family) -> None:
    _critical_failed_on_claude(family)
    now = datetime.now(UTC)
    for minutes in (0, 1, 2, 30, 90):
        _engine(family, now + timedelta(minutes=minutes, seconds=31)).tick(family.db)
    assert len(FakeChannel.sent) == 1
    # No flood of 'suppressed' rows either: an already-sent alert isn't re-queued.
    assert family.db.execute("SELECT COUNT(*) FROM wires").fetchone()[0] == 1
    later = now + timedelta(hours=7)
    _engine(family, later).tick(family.db)
    _engine(family, later + timedelta(seconds=31)).tick(family.db)
    assert len(FakeChannel.sent) == 2  # the dedupe window ran out


def test_retry_wait_doubles_up_to_the_dedupe_window() -> None:
    waits = [retry_wait(n, 5, 6).total_seconds() / 60 for n in range(0, 9)]
    assert waits == [0, 5, 10, 20, 40, 80, 160, 320, 360]


def test_a_failing_wire_backs_off_instead_of_firing_every_loop(family: Family) -> None:
    """#103: a dead channel re-fired the same P1 (and woke the agent) on every loop."""
    _critical_failed_on_claude(family)
    FakeChannel.works = False
    start = datetime.now(UTC)
    for seconds in range(0, 60 * 60, 30):  # an hour of 30-second engine loops
        _engine(family, start + timedelta(seconds=seconds)).tick(family.db)
    statuses = [r[0] for r in family.db.execute("SELECT status FROM wires ORDER BY created_at")]
    assert statuses and set(statuses) == {"failed"}
    assert len(statuses) <= 5  # tries at ~0, 5, 15, 35 min — not ~120
    FakeChannel.works = True
    later = start + timedelta(hours=2)
    _engine(family, later).tick(family.db)
    _engine(family, later + timedelta(seconds=31)).tick(family.db)
    assert family.db.execute("SELECT COUNT(*) FROM wires WHERE status='sent'").fetchone()[0] == 1


def test_the_agent_words_a_p1(family: Family) -> None:
    _critical_failed_on_claude(family)
    now = datetime.now(UTC)
    _engine(family, now).tick(family.db)
    [key] = [
        r["key"].removeprefix("p1_pending:")
        for r in family.db.execute("SELECT key FROM family WHERE key LIKE 'p1_pending:%'")
    ]
    _boss(
        family,
        Script(
            call(
                "word_p1",
                dedupe_key=key,
                text="Critical job on demo is blocked after Claude. Please look.",
            ),
            call("end_tick", summary="worded"),
        ),
    )
    _engine(family, now + timedelta(seconds=1)).tick(family.db)  # words arrived: send now
    assert FakeChannel.sent == ["Critical job on demo is blocked after Claude. Please look."]


def test_the_agent_cannot_invent_or_suppress_a_p1(family: Family) -> None:
    model = Script(
        call("word_p1", dedupe_key="p1:made:up", text="fake alarm"), call("end_tick", summary="s")
    )
    _boss(family, model)
    assert "refused" in [str(m.content) for m in model.seen[-1] if m.type == "tool"][0]


def test_stopping_the_engine_triggers_the_lookout(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    from borgata import lookout
    from borgata.config import LookoutConfig, WireConfig

    now = datetime.now(UTC)
    _engine(family, now).tick(family.db)  # a live engine leaves a heartbeat
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    lookout._memory.clear()  # its in-process dedupe (for an unwritable DB) is module state
    monkeypatch.setattr(lookout.subprocess, "run", fake_run)
    monkeypatch.setattr(lookout.keyring, "get_password", lambda *a: None)
    wire = WireConfig(imessage_to="+10000000000")
    assert not lookout.run_once(
        family.settings.db_path, now + timedelta(minutes=2), LookoutConfig(), wire
    )
    # The engine stops: no more heartbeats. Six minutes later the Lookout fires.
    assert lookout.run_once(
        family.settings.db_path, now + timedelta(minutes=6), LookoutConfig(), wire
    )
    assert calls and calls[0][0] == "osascript"


# ------------------------------------------------------------------ the Underboss agent


def _boss(family: Family, model: Script | None, fallback: bool = False) -> str:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, hit_id)
    return underboss_tick(family.db, family.settings, REG, hit_id, model=model, fallback=fallback)


def test_an_order_reaches_the_right_consigliere_and_nowhere_else(
    family: Family, make_repo: MakeRepo
) -> None:
    other = enlist(family.db, survey(make_repo("other")), REG)
    rackets_repo.set_blessed(family.db, other.id, True)
    _boss(
        family,
        Script(
            call(
                "send_order", racket_id="demo", text="Deadline Friday: finish the export job first."
            ),
            call("end_tick", summary="ordered"),
        ),
    )
    assert family_db.get_json(family.db, "orders:demo")
    assert family_db.get_json(family.db, f"orders:{other.id}") is None
    report = _engine(family).tick(family.db)
    assert report.wakes == {"demo"}  # only demo's Consigliere is woken

    def brief_for(racket_id: str) -> str:
        r = rackets_repo.get(family.db, racket_id)
        assert r is not None
        ctx = TickContext(family.db, family.settings, REG, r, "h-x", Budget(5, 1000, 60))
        return muster.brief(ctx)

    assert "finish the export job first" in brief_for("demo")
    assert "finish the export job first" not in brief_for(other.id)
    assert "finish the export job first" not in brief_for("demo")  # read once


def test_roll_call_shows_no_racket_internals(family: Family) -> None:
    family.job(title="Very secret job title", description="internal details")
    model = Script(call("roll_call"), call("end_tick", summary="s"))
    _boss(family, model)
    text = [str(m.content) for m in model.seen[-1] if m.type == "tool"][0]
    assert "demo" in text and "Very secret job title" not in text
    assert "internal details" not in text


def test_morning_word_by_the_agent_and_by_template(family: Family) -> None:
    family.settings.engine.morning_hour = 0
    _boss(
        family, Script(call("write_morning_word", text="All quiet."), call("end_tick", summary="s"))
    )
    assert family_db.get_json(family.db, "morning_word")["text"] == "All quiet."
    family.db.execute("DELETE FROM family WHERE key = 'morning_word'")
    _boss(family, Script(ConnectionError("model down")))
    word = family_db.get_json(family.db, "morning_word")
    assert word["by"] == "template" and "Morning Word" in word["text"]


def test_underboss_guards(family: Family) -> None:
    from borgata.underboss.engine import control
    from tests.vetting_fixtures import FAKE_KEY

    control.set_paused(family.db, "demo", True, actor="don")
    model = Script(
        call("resume_racket", racket_id="demo", reason="looks fine"),
        call("raise_family_sitdown", question=f"use aws_access_key_id = {FAKE_KEY}?"),
        call("send_order", racket_id="ghost", text="hello"),
        call("boost_racket", racket_id="demo", hours=100),
        call("send_order", racket_id="demo", text="hurry up"),
        call("end_tick", summary="s"),
    )
    _boss(family, model)
    results = [str(m.content) for m in model.seen[-1] if m.type == "tool"]
    assert results[0].startswith("refused") and "Don paused" in results[0]
    assert results[1].startswith("refused") and "Omertà" in results[1]
    assert results[2].startswith("refused")
    assert "bad arguments" in results[3]
    # D-033: a paused racket is off limits to the Underboss
    assert results[4].startswith("refused") and "paused" in results[4]
    r = rackets_repo.get(family.db, "demo")
    assert r is not None and r.status == "paused"


def test_family_sitdown_is_raised(family: Family) -> None:
    _boss(
        family,
        Script(
            call(
                "raise_family_sitdown",
                question="Pause the P4 rackets this week?",
                options=["yes", "no"],
            ),
            call("end_tick", summary="s"),
        ),
    )
    row = family.db.execute("SELECT question, status FROM family_sitdowns").fetchone()
    assert row["status"] == "open" and "P4" in row["question"]


def test_engine_wakes_the_underboss_for_the_right_reasons(family: Family) -> None:
    family.settings.engine.underboss_agent = True
    family.settings.engine.morning_hour = 23 if datetime.now().hour < 23 else 24
    spawned: list[str] = []
    engine = _engine(family)
    engine.spawn_boss = lambda s, h: spawned.append(h) or 0
    report = engine.tick(family.db)
    assert (
        report.boss
        and "schedule"
        in family.db.execute(
            "SELECT detail FROM ledger WHERE action = 'underboss_woken'"
        ).fetchone()["detail"]
    )
    hits_repo.finish(family.db, report.boss[0], status="succeeded", exit_reason="done")
    assert engine.tick(family.db).boss == []  # not due again
    _critical_failed_on_claude(family)
    assert engine.tick(family.db).boss != []  # a P1 needs words


def test_a_secret_in_agent_writing_raises_an_omerta_p1(family: Family) -> None:
    """§8.6: a secret in a contract, dossier or kick-up is refused AND fires a P1."""
    from borgata.consigliere.runner import run_tick as consigliere_tick
    from tests.vetting_fixtures import FAKE_KEY

    job = family.job()
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db,
            role="consigliere",
            model="scripted",
            racket_id="demo",
            job_id=None,
            crew="local",
        )
        hits_repo.claim_start(family.db, hit_id)
    secret = f"aws_access_key_id = {FAKE_KEY}"
    consigliere_tick(
        family.db,
        family.settings,
        REG,
        hit_id,
        model=Script(
            call("send_capo", job_id=job.id, contract=f"Deploy with\n{secret}\n"),
            call(
                "update_page",
                page="creds",
                content=f"# Creds\n\n{secret}\n",
                sources=["raw/x"],
                kind="gotcha",
                summary="creds",
            ),
            call("end_tick", summary="s"),
        ),
    )
    rows = family.db.execute("SELECT detail FROM ledger WHERE action = 'omerta_finding'").fetchall()
    assert len(rows) == 2 and all(FAKE_KEY not in r["detail"] for r in rows)
    _tick_twice(family)
    assert any("Omert" in m or "secret" in m.lower() for m in FakeChannel.sent)


def test_morning_word_leads_with_the_review_queue(family: Family) -> None:
    from borgata.underboss.agent.morning_word import template

    job = family.job()
    family.db.execute("UPDATE jobs SET status='in_review' WHERE id=?", (job.id,))
    text = template(family.db)
    assert "Waiting for your review: 1" in text.splitlines()[2]


def test_paused_racket_is_quiet_for_the_underboss(family: Family) -> None:
    """D-033: roll call and the Morning Word name a paused racket and say nothing more."""
    from borgata.underboss.agent.morning_word import template
    from borgata.underboss.engine import control

    family.db.execute("UPDATE rackets SET blessed = 1 WHERE id = 'demo'")
    control.set_paused(family.db, "demo", True, actor="don")
    word = template(family.db)
    assert "Paused: " in word and "done," not in word
    model = Script(call("roll_call"), call("end_tick", summary="s"))
    _boss(family, model)
    roll = [str(m.content) for m in model.seen[-1] if m.type == "tool"][0]
    assert '"status": "paused"' in roll and "open_sitdowns" not in roll
