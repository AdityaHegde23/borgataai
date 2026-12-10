"""Engine ↔ Consigliere: wakes, schedule, agent lanes, lost ticks, PR polling."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from borgata.config import Settings
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db import whispers
from borgata.plugins.protocols import PrState
from borgata.underboss.engine.loop import Engine
from tests.conftest import Family, MakeRepo, pushing
from tests.fakes import FakeFront, fake_registry


class Spawns:
    def __init__(self) -> None:
        self.ticks: list[str] = []

    def tick(self, settings: Settings, hit_id: str) -> int:
        self.ticks.append(hit_id)
        return 0

    def capo(self, settings: Settings, hit_id: str) -> int:
        return 0


def _engine(family: Family, spawns: Spawns, now: datetime | None = None) -> Engine:
    family.settings.engine.direct_dispatch = False  # Consigliere mode (the default)
    engine = Engine(
        family.settings,
        fake_registry(),
        spawn=spawns.capo,
        spawn_tick=spawns.tick,
        clock=(lambda: now) if now else lambda: datetime.now(UTC),
    )
    engine._reconcile = lambda *a: None  # type: ignore[method-assign]  # no real runners here
    return engine


@pytest.fixture(autouse=True)
def _front() -> None:
    FakeFront.state = PrState("open")


def test_first_tick_is_scheduled_and_then_waits(family: Family) -> None:
    spawns = Spawns()
    report = _engine(family, spawns).tick(family.db)
    assert len(report.ticks) == 1
    hit = hits_repo.get(family.db, report.ticks[0])
    assert hit is not None and hit.role == "consigliere" and hit.crew == "local"
    assert family_db.get(family.db, "dossier_lint:demo")  # weekly lint ran
    family_db.put(family.db, "consigliere_last_tick:demo", "2099-01-01T00:00:00.000Z")
    hits_repo.finish(family.db, hit.id, status="succeeded", exit_reason="done")
    assert _engine(family, spawns).tick(family.db).ticks == []  # not due, nothing new


def test_events_wake_the_consigliere(family: Family) -> None:
    family_db.put(family.db, "consigliere_last_tick:demo", datetime.now(UTC).isoformat())
    spawns = Spawns()
    whispers.add(family.db, "job_added", racket_id="demo")
    report = _engine(family, spawns).tick(family.db)
    assert len(report.ticks) == 1
    assert family_db.get(family.db, "consigliere_wake:demo") is None  # consumed by the wake


def test_kickups_do_not_wake_their_own_consigliere(family: Family) -> None:
    family_db.put(family.db, "consigliere_last_tick:demo", datetime.now(UTC).isoformat())
    whispers.add(family.db, "kickup", racket_id="demo")
    assert _engine(family, Spawns()).tick(family.db).ticks == []


def test_one_tick_per_racket_and_agent_lanes(family: Family, make_repo: MakeRepo) -> None:
    from borgata.recruiter import enlist, survey

    other = enlist(
        family.db,
        pushing(survey(make_repo("other"))),
        fake_registry(),
    )
    rackets_repo.set_blessed(family.db, other.id, True)
    spawns = Spawns()
    report = _engine(family, spawns).tick(family.db)
    assert len(report.ticks) == 1  # one local agent lane
    assert _engine(family, spawns).tick(family.db).ticks == []  # lane busy, racket busy
    family.db.execute("UPDATE rackets SET consigliere_crew = 'claude' WHERE id = ?", (other.id,))
    running = {h.racket_id for h in hits_repo.with_status(family.db, "running")}
    report = _engine(family, spawns).tick(family.db)
    started = {hits_repo.get(family.db, h).racket_id for h in report.ticks}  # type: ignore[union-attr]
    assert started and not started & running  # the Claude lane takes the other racket


def test_unblessed_and_lying_low_get_no_ticks(family: Family) -> None:
    rackets_repo.set_blessed(family.db, "demo", False)
    assert _engine(family, Spawns()).tick(family.db).ticks == []
    rackets_repo.set_blessed(family.db, "demo", True)
    family_db.put(family.db, "lying_low", "1")
    assert _engine(family, Spawns()).tick(family.db).ticks == []


def test_a_lost_tick_is_closed_and_the_racket_woken_again(family: Family) -> None:
    spawns = Spawns()
    [hit_id] = _engine(family, spawns).tick(family.db).ticks
    engine = Engine(
        family.settings,
        fake_registry(),
        spawn=spawns.capo,
        spawn_tick=spawns.tick,
        clock=lambda: datetime.now(UTC) + timedelta(minutes=5),
    )
    report = engine.tick(family.db)  # no runner pid ever appeared: lost after the grace
    assert hit_id in report.lost
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.status == "killed"
    assert len(report.ticks) == 1  # the racket is due again, and gets a fresh tick


def _in_review(family: Family) -> str:
    job = family.job()
    family.db.execute(
        "UPDATE jobs SET status='in_review', pr_url='https://example.test/pr/1' WHERE id=?",
        (job.id,),
    )
    return job.id


def test_merged_pr_finishes_the_job(family: Family) -> None:
    job_id = _in_review(family)
    FakeFront.state = PrState("merged")
    report = _engine(family, Spawns()).tick(family.db)
    assert report.prs == [job_id]
    job = jobs_repo.get(family.db, job_id)
    assert job is not None and job.status == "done"
    kinds = [r["kind"] for r in family.db.execute("SELECT kind FROM kickups")]
    assert "done" in kinds


def test_rejected_pr_goes_back_with_feedback(family: Family) -> None:
    job_id = _in_review(family)
    FakeFront.state = PrState("rejected", "use the existing helper")
    _engine(family, Spawns()).tick(family.db)
    job = jobs_repo.get(family.db, job_id)
    assert job is not None and job.status == "ready"
    assert family_db.get(family.db, f"pr_feedback:{job_id}") == "use the existing helper"
    assert (
        family.db.execute("SELECT COUNT(*) FROM whispers WHERE type = 'pr_rejected'").fetchone()[0]
        == 1
    )


def test_prs_are_polled_at_most_every_ten_minutes(family: Family) -> None:
    _in_review(family)
    now = datetime.now(UTC)
    _engine(family, Spawns(), now).tick(family.db)
    FakeFront.state = PrState("merged")
    assert _engine(family, Spawns(), now + timedelta(minutes=5)).tick(family.db).prs == []
    assert _engine(family, Spawns(), now + timedelta(minutes=11)).tick(family.db).prs != []


def test_a_running_tick_is_not_lost_and_no_second_tick_starts(family: Family) -> None:
    """Regression: the liveness check matched the Capo module for every role, so a live
    Consigliere tick looked lost after one engine tick and a second one started beside it."""
    import subprocess
    import sys

    from borgata.capo.dispatcher import hit_dir_for
    from borgata.capo.runner import RUNNER_PID

    spawns = Spawns()
    [hit_id] = _engine(family, spawns).tick(family.db).ticks
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "borgata.consigliere.runner"]
    )
    try:
        hit_dir = hit_dir_for(family.settings, hit_id)
        hit_dir.mkdir(parents=True, exist_ok=True)
        (hit_dir / RUNNER_PID).write_text(str(proc.pid))
        family_db.put(family.db, "consigliere_wake:demo", "now")  # news arrives meanwhile
        later = datetime.now(UTC) + timedelta(minutes=5)
        report = _engine(family, spawns, later).tick(family.db)
        assert hit_id not in report.lost and report.ticks == []
        hit = hits_repo.get(family.db, hit_id)
        assert hit is not None and hit.status == "running"
    finally:
        proc.kill()


def test_two_ticks_of_one_racket_never_run_at_once(family: Family) -> None:
    from borgata.consigliere.runner import _racket_lock
    from borgata.db import rackets as rackets_repo

    racket = rackets_repo.get(family.db, "demo")
    assert racket is not None
    with _racket_lock(racket) as first:
        assert first
        with _racket_lock(racket) as second:
            assert not second
    with _racket_lock(racket) as again:
        assert again


def test_idle_racket_with_startable_work_gets_a_tick(family: Family) -> None:
    family.job()  # a task that could start
    spawns = Spawns()
    [first] = _engine(family, spawns).tick(family.db).ticks
    hits_repo.finish(family.db, first, status="succeeded", exit_reason="finished: s")
    family_db.put(family.db, "consigliere_last_tick:demo", datetime.now(UTC).isoformat())
    soon = datetime.now(UTC) + timedelta(minutes=5)
    assert _engine(family, spawns, soon).tick(family.db).ticks == []  # not yet
    later = datetime.now(UTC) + timedelta(minutes=31)
    assert len(_engine(family, spawns, later).tick(family.db).ticks) == 1


def test_dons_new_job_gets_the_local_lane_before_a_routine_underboss_tick(
    family: Family,
) -> None:
    """#104: one local lane; Don's job waited behind the Underboss's routine tick."""
    family.settings.engine.underboss_agent = True
    family.settings.engine.underboss_crew = "local"
    family.settings.engine.local_agent_lanes = 1
    family.settings.engine.morning_hour = 24  # no Morning Word in this test
    family_db.put(family.db, "consigliere_last_tick:demo", datetime.now(UTC).isoformat())
    whispers.add(family.db, "job_added", racket_id="demo")
    spawns = Spawns()
    engine = _engine(family, spawns)
    bosses: list[str] = []
    engine.spawn_boss = lambda s, h: bosses.append(h) or 0
    report = engine.tick(family.db)  # the Underboss is due on schedule too
    assert len(report.ticks) == 1 and report.boss == []
    hits_repo.finish(family.db, report.ticks[0], status="succeeded", exit_reason="done")
    assert engine.tick(family.db).boss != []  # its turn comes next loop
