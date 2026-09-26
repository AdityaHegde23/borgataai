"""`borgata stop` / `borgata start`: pause everything, resume where it left off."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from borgata import cli, daemons, lookout
from borgata.capo.dispatcher import enqueue_capo, run_hit
from borgata.config import LookoutConfig, WireConfig
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.plugins.registry import get_registry
from borgata.underboss.engine import control
from borgata.underboss.engine.loop import Engine, spawn_runner
from tests.conftest import Family


def _running_hit(family: Family) -> str:
    family.mode("sleep")  # the fake prints its init event (session sess-123), then sleeps
    job = family.job()
    queued = enqueue_capo(family.db, family.settings, get_registry(), job.id, "local")
    hits_repo.claim_start(family.db, queued.hit_id)
    spawn_runner(family.settings, queued.hit_id)
    deadline = time.time() + 20
    while time.time() < deadline:
        hit = hits_repo.get(family.db, queued.hit_id)
        if hit and hit.pid and family.calls():
            time.sleep(0.5)  # let the init event reach the output file
            return queued.hit_id
        time.sleep(0.2)
    raise AssertionError("hit never started")


def test_stop_pauses_and_start_resumes_the_same_session(family: Family) -> None:
    hit_id = _running_hit(family)
    counts = control.stand_down(family.db, family.settings)
    assert counts["capo_hits"] == 1
    assert control.wait_for_capos(family.db) == 0
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.status == "killed" and hit.session_id == "sess-123"
    assert hit.job_id
    job = jobs_repo.get(family.db, hit.job_id)
    assert job is not None and job.status == "ready" and job.attempts == 0
    assert family_db.get(family.db, "stopped") == "1" and family_db.lying_low(family.db)

    # While stopped the engine does nothing at all.
    report = Engine(family.settings, get_registry(), spawn=lambda s, h: 0).tick(family.db)
    assert report.started == [] and report.enqueued == []

    control.stand_up(family.db)
    assert family_db.get(family.db, "stopped") is None and not family_db.lying_low(family.db)

    # The job runs again and the Capo continues its interrupted session on the same turf.
    family.mode("success")
    again = enqueue_capo(family.db, family.settings, get_registry(), hit.job_id, "local")
    hits_repo.claim_start(family.db, again.hit_id)
    out = run_hit(family.db, family.settings, get_registry(), again.hit_id)
    assert out.status == "succeeded"
    last = family.calls()[-1]
    assert last["argv"][last["argv"].index("--resume") + 1] == "sess-123"
    assert "You were interrupted" in last["stdin"]


def test_stop_keeps_lying_low_if_don_had_it_on(family: Family) -> None:
    control.lay_low(family.db, family.settings, on=True, now=False, actor="don")
    control.stand_down(family.db, family.settings)
    control.stand_down(family.db, family.settings)  # twice is harmless
    control.stand_up(family.db)
    assert family_db.lying_low(family.db)


def test_a_failed_hit_is_not_resumed(family: Family) -> None:
    family.mode("error")
    first = family.send(family.job())
    assert first.status == "failed"
    job = family.db.execute("SELECT id FROM jobs").fetchone()["id"]
    family.db.execute("UPDATE jobs SET status='ready' WHERE id=?", (job,))
    family.mode("success")
    again = enqueue_capo(family.db, family.settings, get_registry(), job, "local")
    hits_repo.claim_start(family.db, again.hit_id)
    run_hit(family.db, family.settings, get_registry(), again.hit_id)
    assert "--resume" not in family.calls()[-1]["argv"]  # only pauses resume, not failures


def test_the_lookout_stays_quiet_while_stopped(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    import subprocess as sp

    def fake_run(args: list[str], **kw: Any) -> sp.CompletedProcess[str]:
        calls.append(args)
        return sp.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(lookout.subprocess, "run", fake_run)
    monkeypatch.setattr(lookout.keyring, "get_password", lambda *a: None)
    Engine(family.settings, get_registry(), spawn=lambda s, h: 0).tick(family.db)  # heartbeat
    control.stand_down(family.db, family.settings)
    later = datetime.now(UTC) + timedelta(hours=3)
    wire = WireConfig(imessage_to="+10000000000")
    assert not lookout.run_once(family.settings.db_path, later, LookoutConfig(), wire)
    assert calls == []
    control.stand_up(family.db)
    assert lookout.run_once(family.settings.db_path, later, LookoutConfig(), wire)


def test_pidfile_daemons_start_stop_status(
    family: Family, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(daemons, "mode", lambda: "pidfile")
    # Harmless stand-ins that look like borgata processes to the pid check.
    sleeper = tmp_path / "borgata_sleeper.py"
    sleeper.write_text("import time\ntime.sleep(120)\n")
    monkeypatch.setattr(daemons, "DAEMONS", {"underboss": [], "books": []})
    monkeypatch.setattr(daemons, "command", lambda name: [sys.executable, str(sleeper)])
    assert daemons.start(family.settings) == ["underboss", "books"]
    assert daemons.start(family.settings) == []  # already running
    assert daemons.status(family.settings) == {"underboss": True, "books": True}
    assert sorted(daemons.stop(family.settings)) == ["books", "underboss"]
    assert daemons.status(family.settings) == {"underboss": False, "books": False}


def test_cli_stop_and_start(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_settings", lambda: family.settings)
    monkeypatch.setattr(daemons, "stop", lambda s, names=None: ["underboss", "lookout"])
    monkeypatch.setattr(daemons, "start", lambda s, names=None: list(names or []))
    monkeypatch.setattr(daemons, "mode", lambda: "pidfile")
    runner = CliRunner()
    out = runner.invoke(cli.app, ["stop"]).output
    assert "daemons down: underboss, lookout" in out and "borgata start" in out
    assert family_db.get(family.db, "stopped") == "1"
    out = runner.invoke(cli.app, ["start", "--no-books"]).output
    assert "started: underboss, lookout" in out
    assert family_db.get(family.db, "stopped") is None
