"""Engine integration: dispatch, lanes, kills, stalls, reconcile, routing, concurrency."""

from __future__ import annotations

import os
import signal
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from borgata.capo.dispatcher import hit_dir_for, run_hit
from borgata.capo.runner import RUNNER_PID
from borgata.config import Settings
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import whispers
from borgata.db.connection import connect
from borgata.plugins.registry import get_registry
from borgata.underboss.engine import control
from borgata.underboss.engine.loop import Engine, spawn_runner
from tests.conftest import Family


def inline_spawn(settings: Settings, hit_id: str) -> int:
    """Run the hit synchronously in this process (deterministic ticks)."""
    conn = connect(settings.db_path)
    (hit_dir_for(settings, hit_id)).mkdir(parents=True, exist_ok=True)
    (hit_dir_for(settings, hit_id) / RUNNER_PID).write_text(str(os.getpid()))
    run_hit(conn, settings, get_registry(), hit_id)
    conn.close()
    return os.getpid()


def deferred_spawn(started: list[str]):  # noqa: ANN201
    def spawn(settings: Settings, hit_id: str) -> int:
        started.append(hit_id)
        return 0

    return spawn


def _engine(family: Family, spawn=inline_spawn, **clock: object) -> Engine:  # noqa: ANN001
    return Engine(family.settings, get_registry(), spawn=spawn, **clock)  # type: ignore[arg-type]


def _status(family: Family, job_id: str) -> str:
    job = jobs_repo.get(family.db, job_id)
    assert job is not None
    return job.status


def test_heartbeat_and_direct_dispatch_one_local_lane(family: Family) -> None:
    a, b = family.job(title="a"), family.job(title="b")
    started: list[str] = []
    engine = _engine(family, spawn=deferred_spawn(started))
    report = engine.tick(family.db)
    assert family.db.execute(
        "SELECT value FROM family WHERE key = 'underboss_heartbeat'"
    ).fetchone()
    assert len(report.enqueued) == 1 and len(report.started) == 1  # one local Capo at a time
    hit = hits_repo.get(family.db, report.started[0])
    assert hit is not None and hit.status == "running" and hit.crew == "local"
    assert {_status(family, a.id), _status(family, b.id)} == {"in_progress", "backlog"}
    assert engine.tick(family.db).started == []  # lane still busy


def test_hits_run_end_to_end_and_the_next_job_follows(family: Family) -> None:
    a, b = family.job(title="a"), family.job(title="b")
    engine = _engine(family)
    engine.tick(family.db)
    engine.tick(family.db)
    assert _status(family, a.id) == "vetting" and _status(family, b.id) == "vetting"
    assert len(family.calls()) == 2


def test_p1_racket_goes_to_claude(family: Family) -> None:
    family.db.execute("UPDATE rackets SET priority = 'P1'")
    family.job()
    started: list[str] = []
    report = _engine(family, spawn=deferred_spawn(started)).tick(family.db)
    hit = hits_repo.get(family.db, report.started[0])
    assert hit is not None and hit.crew == "claude" and hit.model == "opus"


def test_lying_low_stops_dispatch(family: Family) -> None:
    family.job()
    family.db.execute("INSERT INTO family (key, value) VALUES ('lying_low', '1')")
    report = _engine(family).tick(family.db)
    assert report.enqueued == [] and report.started == []


def test_paused_racket_gets_no_work(family: Family) -> None:
    family.job()
    control.set_paused(family.db, "demo", True, actor="don")
    assert _engine(family).tick(family.db).started == []
    control.set_paused(family.db, "demo", False, actor="don")
    assert _engine(family).tick(family.db).started != []


def test_whispers_are_consumed_and_mark_wakes(family: Family) -> None:
    whispers.add(family.db, "job_added", racket_id="demo")
    report = _engine(family, spawn=deferred_spawn([])).tick(family.db)
    assert report.wakes == {"demo"} and report.whispers == 1
    assert (
        family.db.execute("SELECT COUNT(*) FROM whispers WHERE consumed_at IS NULL").fetchone()[0]
        == 0
    )
    assert family.db.execute(
        "SELECT value FROM family WHERE key = 'consigliere_wake:demo'"
    ).fetchone()


def _running_real_hit(family: Family) -> str:
    """Start a hit in a real runner process with the fake in sleep mode."""
    family.mode("sleep")
    family.job()
    report = _engine(family, spawn=spawn_runner).tick(family.db)
    [hit_id] = report.started
    deadline = time.time() + 20
    while time.time() < deadline:
        hit = hits_repo.get(family.db, hit_id)
        runner_up = (hit_dir_for(family.settings, hit_id) / RUNNER_PID).exists()
        if hit and hit.pid and runner_up and family.calls():
            return hit_id
        time.sleep(0.2)
    raise AssertionError("runner never started claude")


def _wait_status(family: Family, hit_id: str, statuses: set[str], timeout: float = 20) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        hit = hits_repo.get(family.db, hit_id)
        if hit and hit.status in statuses:
            return hit.status
        time.sleep(0.2)
    raise AssertionError(f"hit never reached {statuses}")


def test_kill_whisper_kills_a_running_hit(family: Family) -> None:
    hit_id = _running_real_hit(family)
    whispers.add(family.db, "kill_hit", payload={"hit": hit_id})
    report = _engine(family, spawn=spawn_runner).tick(family.db)
    assert report.killed == [hit_id]
    assert _wait_status(family, hit_id, {"killed"}) == "killed"
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.job_id
    assert _status(family, hit.job_id) == "failed"


def test_lay_low_now_kills_and_requeues(family: Family) -> None:
    hit_id = _running_real_hit(family)
    killed = control.lay_low(family.db, family.settings, on=True, now=True, actor="don")
    assert killed == [hit_id]
    assert _wait_status(family, hit_id, {"killed"}) == "killed"
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.job_id
    job = jobs_repo.get(family.db, hit.job_id)
    assert job is not None and job.status == "ready" and job.attempts == 0


def test_stalled_hit_is_killed(family: Family) -> None:
    hit_id = _running_real_hit(family)
    family.settings.engine.stall_min = 0.0
    time.sleep(0.05)
    report = _engine(family, spawn=spawn_runner).tick(family.db)
    assert hit_id in report.killed
    assert _wait_status(family, hit_id, {"timeout"}) == "timeout"


def test_engine_restart_leaves_running_hits_alone(family: Family) -> None:
    hit_id = _running_real_hit(family)
    report = _engine(family, spawn=spawn_runner).tick(family.db)  # a "new" engine
    assert report.lost == [] and report.killed == []
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.status == "running"
    control.kill_hit(family.db, family.settings, hit_id, "don", actor="don")
    _wait_status(family, hit_id, {"killed"})


def test_reboot_reconcile_requeues_lost_hits(family: Family) -> None:
    """Kill runner and claude outright (as a reboot would); the next tick fixes state."""
    hit_id = _running_real_hit(family)
    runner_pid = int((hit_dir_for(family.settings, hit_id) / RUNNER_PID).read_text())
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.pid
    os.kill(runner_pid, signal.SIGKILL)
    os.killpg(hit.pid, signal.SIGKILL)
    time.sleep(0.3)
    started: list[str] = []
    report = _engine(family, spawn=deferred_spawn(started)).tick(family.db)
    assert report.lost == [hit_id]
    lost = hits_repo.get(family.db, hit_id)
    assert lost is not None and lost.status == "killed" and lost.exit_reason == "killed: lost"
    assert lost.job_id
    job = jobs_repo.get(family.db, lost.job_id)
    assert job is not None and job.attempts == 0
    # The requeued job is dispatched again in the same tick, on a fresh hit.
    assert len(report.started) == 1 and report.started[0] != hit_id


def test_bank_closed_reroutes_optional_claude_work_and_holds_p1(family: Family) -> None:
    from borgata import bank

    bank.close(family.db, by="don", reason="test")
    job = family.job()
    from borgata.capo.dispatcher import enqueue_capo

    queued = enqueue_capo(family.db, family.settings, get_registry(), job.id, "claude")
    assert queued.crew == "local"  # optional Claude request → local while closed
    family.db.execute("UPDATE rackets SET priority = 'P1'")
    p1 = family.job(title="p1 work")
    q1 = enqueue_capo(family.db, family.settings, get_registry(), p1.id, "local")
    assert q1.crew == "claude"
    started: list[str] = []
    report = _engine(family, spawn=deferred_spawn(started)).tick(family.db)
    assert q1.hit_id not in report.started  # Claude-floor work waits for the Bank
    assert queued.hit_id in report.started


def test_waiting_local_hit_upgrades_to_claude(family: Family) -> None:
    from borgata import bank
    from borgata.capo.dispatcher import enqueue_capo

    bank.observe(
        family.db,
        {"status": "allowed", "unifiedWindows": {"seven_day": {"utilization": 0.4, "resetsAt": 0}}},
        family.settings.engine,
    )
    busy = family.job(title="busy")
    first = enqueue_capo(family.db, family.settings, get_registry(), busy.id, "local")
    hits_repo.claim_start(family.db, first.hit_id)  # occupies the local lane
    waiting = family.job(title="waiting")
    second = enqueue_capo(family.db, family.settings, get_registry(), waiting.id, "local")
    later = datetime.now(UTC) + timedelta(minutes=25)
    started: list[str] = []
    engine = _engine(family, spawn=deferred_spawn(started), clock=lambda: later)
    engine._reconcile = lambda *a: None  # type: ignore[method-assign]  # no runner for `first`
    report = engine.tick(family.db)
    assert second.hit_id in report.rerouted and second.hit_id in report.started
    hit = hits_repo.get(family.db, second.hit_id)
    assert hit is not None and hit.crew == "claude"


def test_starvation_boost_and_stale_kickup(family: Family) -> None:
    job = family.job()
    jobs_repo.set_status(family.db, job.id, "ready")
    family.db.execute("UPDATE jobs SET created_at = '2026-01-01T00:00:00.000Z'")
    family.db.execute("INSERT INTO family (key, value) VALUES ('lying_low', '1')")
    engine = _engine(family, spawn=deferred_spawn([]))
    engine.tick(family.db)
    assert family.db.execute("SELECT value FROM family WHERE key = 'boost:demo'").fetchone()
    kick = family.db.execute("SELECT kind FROM kickups WHERE racket_id = 'demo'").fetchone()
    assert kick is not None and kick["kind"] == "risk"
    engine.tick(family.db)
    assert family.db.execute("SELECT COUNT(*) FROM kickups").fetchone()[0] == 1  # once a day


def test_two_engines_never_double_dispatch(family: Family) -> None:
    """Many jobs, two engines ticking at once on separate connections."""
    family.settings.engine.claude_capo_lanes = 50
    family.db.execute("UPDATE rackets SET priority = 'P1'")  # claude lane: lots of room
    for n in range(12):
        family.job(title=f"job {n}")
    started: list[str] = []
    lock = threading.Lock()

    def spawn(settings: Settings, hit_id: str) -> int:
        with lock:
            started.append(hit_id)
        return 0

    def run() -> None:
        conn = connect(family.settings.db_path)
        engine = Engine(family.settings, get_registry(), spawn=spawn)
        engine._reconcile = lambda *a: None  # type: ignore[method-assign]
        for _ in range(3):
            engine.tick(conn)
        conn.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    per_job = family.db.execute("SELECT job_id, COUNT(*) AS n FROM hits GROUP BY job_id").fetchall()
    assert len(per_job) == 12 and all(r["n"] == 1 for r in per_job)
    assert len(started) == len(set(started)) == 12


def test_capo_learns_the_bank_from_the_stream(family: Family) -> None:
    family.rate(
        {
            "status": "allowed_warning",
            "rateLimitType": "seven_day",
            "resetsAt": 0,
            "unifiedWindows": {"seven_day": {"utilization": 0.97, "resetsAt": 0}},
        }
    )
    family.send(family.job(), "claude")
    usage = family_db.get_json(family.db, "bank_usage")
    assert usage["seven_day"]["utilization"] == 0.97
    assert family_db.get(family.db, "bank") == "closed"


@pytest.fixture(autouse=True)
def _cleanup_runners(family: Family) -> object:
    yield None
    for hit in hits_repo.with_status(family.db, "running"):
        control.kill_hit(family.db, family.settings, hit.id, "don", actor="test")
