"""P1 rules (docs/PROJECT.md §8.6): each rule fires, and doesn't, from DB state built directly."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest

from borgata.config import P1Config
from borgata.underboss.engine import p1
from borgata.underboss.engine.p1 import P1Alert, evaluate, iso, mark_evaluated

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
CFG = P1Config()
GB = 1024**3


class _Usage(NamedTuple):
    total: int
    used: int
    free: int


@pytest.fixture(autouse=True)
def _roomy_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p1.shutil, "disk_usage", lambda _p: _Usage(1000 * GB, 500 * GB, 500 * GB))


def racket(
    conn: sqlite3.Connection,
    rid: str = "alpha",
    *,
    priority: str = "P1",
    blessed: int = 1,
    status: str = "active",
    deadline: str | None = None,
) -> str:
    conn.execute(
        "INSERT INTO rackets (id, name, trade, front, blessed, status, priority, deadline, "
        "racket_path, context_path, rules_path, dossier_path, created_at, updated_at) "
        "VALUES (?, ?, 'generic', 'github', ?, ?, ?, ?, '/r', 'c', 'r', '/d', ?, ?)",
        (rid, rid, blessed, status, priority, deadline, iso(NOW), iso(NOW)),
    )
    return rid


def job(
    conn: sqlite3.Connection,
    jid: str,
    rid: str = "alpha",
    *,
    status: str = "ready",
    critical: int = 0,
    crew_used: str | None = None,
) -> str:
    conn.execute(
        "INSERT INTO jobs (id, racket_id, title, description, source, status, critical, "
        "crew_used, created_at, updated_at) VALUES (?, ?, 'secret-ish title', 'details', "
        "'don', ?, ?, ?, ?, ?)",
        (jid, rid, status, critical, crew_used, iso(NOW), iso(NOW)),
    )
    return jid


def sitdown(conn: sqlite3.Connection, sid: str, rid: str, age_h: float, status: str = "open"):
    conn.execute(
        "INSERT INTO sitdowns (id, racket_id, thread_id, question, status, created_at) "
        "VALUES (?, ?, 't', 'THE CONFIDENTIAL QUESTION', ?, ?)",
        (sid, rid, status, iso(NOW - timedelta(hours=age_h))),
    )


def ledger_row(
    conn: sqlite3.Connection, action: str, rid: str | None, at: datetime, detail: str = "{}"
):
    conn.execute(
        "INSERT INTO ledger (ts, actor, racket_id, action, detail) VALUES (?, 'x', ?, ?, ?)",
        (iso(at), rid, action, detail),
    )


def family(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO family (key, value) VALUES (?, ?)", (key, value))


def rules(alerts: list[P1Alert]) -> list[str]:
    return [a.rule for a in alerts]


def test_quiet_family_fires_nothing(db: sqlite3.Connection) -> None:
    racket(db)
    job(db, "j1")
    assert evaluate(db, NOW, CFG) == []


# --- DB / disk ---------------------------------------------------------------------------


def test_disk_nearly_full_by_percent_and_by_bytes(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(p1.shutil, "disk_usage", lambda _p: _Usage(1000 * GB, 960 * GB, 40 * GB))
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key, alert.wake) == ("db", "p1:db:disk", True)
    assert "4% free" in alert.text
    monkeypatch.setattr(
        p1.shutil, "disk_usage", lambda _p: _Usage(10 * GB, int(8.5 * GB), int(1.5 * GB))
    )
    assert rules(evaluate(db, NOW, CFG)) == ["db"]
    monkeypatch.setattr(p1.shutil, "disk_usage", lambda _p: _Usage(10 * GB, 7 * GB, 3 * GB))
    assert evaluate(db, NOW, CFG) == []


def test_db_unwritable(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p1.os, "access", lambda path, mode: not str(path).endswith(".db"))
    [alert] = evaluate(db, NOW, CFG)
    assert alert.dedupe_key == "p1:db:unwritable" and alert.wake


def test_db_writable_normally(db: sqlite3.Connection) -> None:
    path = p1._main_db_path(db)
    assert path is not None and os.access(path, os.W_OK)
    assert evaluate(db, NOW, CFG) == []


def test_db_unreadable(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "empty.db")  # no schema: every read fails
    conn.row_factory = sqlite3.Row
    alerts = evaluate(conn, NOW, CFG)
    assert [a.dedupe_key for a in alerts] == ["p1:db:unreadable"]
    assert alerts[0].wake
    conn.close()


def test_disk_check_uses_the_data_volume(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    seen: list[Path] = []

    def usage(path: Path) -> _Usage:
        seen.append(Path(path))
        return _Usage(100 * GB, 10 * GB, 90 * GB)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    evaluate(db, NOW, CFG)
    assert seen and seen[0].name == "data"


# --- sit-downs ---------------------------------------------------------------------------


def test_sitdown_open_over_4h_on_p1_racket(db: sqlite3.Connection) -> None:
    racket(db)
    sitdown(db, "s1", "alpha", age_h=5)
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key, alert.racket_id) == ("sitdown", "p1:sitdown:s1", "alpha")
    assert "CONFIDENTIAL" not in alert.text and "question" not in alert.text.lower()
    assert not alert.wake


@pytest.mark.parametrize(
    ("priority", "age_h", "status"),
    [("P1", 3, "open"), ("P2", 9, "open"), ("P1", 9, "answered"), ("P1", 9, "cancelled")],
)
def test_sitdown_not_firing(db: sqlite3.Connection, priority: str, age_h: float, status: str):
    racket(db, priority=priority)
    sitdown(db, "s1", "alpha", age_h=age_h, status=status)
    assert evaluate(db, NOW, CFG) == []


def test_sitdown_on_unblessed_or_archived_racket_is_quiet(db: sqlite3.Connection) -> None:
    racket(db, "a", blessed=0)
    racket(db, "b", status="archived")
    sitdown(db, "s1", "a", age_h=9)
    sitdown(db, "s2", "b", age_h=9)
    assert evaluate(db, NOW, CFG) == []


# --- critical jobs -----------------------------------------------------------------------


@pytest.mark.parametrize("status", ["failed", "blocked"])
def test_critical_job_failed_after_claude(db: sqlite3.Connection, status: str) -> None:
    racket(db, priority="P3")
    job(db, "j1", status=status, critical=1, crew_used="claude")
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key, alert.racket_id) == (
        "critical_job",
        "p1:critical_job:j1",
        "alpha",
    )
    assert "secret-ish" not in alert.text  # ids only, no titles


@pytest.mark.parametrize(
    ("status", "critical", "crew"),
    [("failed", 0, "claude"), ("failed", 1, "local"), ("failed", 1, None), ("ready", 1, "claude")],
)
def test_critical_job_not_firing(db: sqlite3.Connection, status: str, critical: int, crew):
    racket(db, priority="P3")
    job(db, "j1", status=status, critical=critical, crew_used=crew)
    assert evaluate(db, NOW, CFG) == []


# --- forbidden actions -------------------------------------------------------------------


@pytest.mark.parametrize("action", ["forbidden_action", "guard_violation"])
def test_forbidden_action_since_last_eval(db: sqlite3.Connection, action: str) -> None:
    racket(db)
    family(db, "p1_last_eval", iso(NOW - timedelta(minutes=1)))
    ledger_row(db, action, "alpha", NOW - timedelta(seconds=10), '{"cmd": "git push --force"}')
    ledger_row(db, action, "alpha", NOW - timedelta(seconds=5))
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key) == ("forbidden_action", "p1:forbidden_action:alpha")
    assert "2x" in alert.text and "push" not in alert.text


def test_forbidden_action_before_last_eval_is_old_news(db: sqlite3.Connection) -> None:
    family(db, "p1_last_eval", iso(NOW - timedelta(minutes=1)))
    ledger_row(db, "guard_violation", "alpha", NOW - timedelta(hours=1))
    ledger_row(db, "job_added", "alpha", NOW - timedelta(seconds=5))
    assert evaluate(db, NOW, CFG) == []


def test_first_evaluation_only_looks_back_the_grace(db: sqlite3.Connection) -> None:
    ledger_row(db, "guard_violation", None, NOW - timedelta(hours=3))
    assert evaluate(db, NOW, CFG) == []
    ledger_row(db, "guard_violation", None, NOW - timedelta(seconds=30))
    [alert] = evaluate(db, NOW, CFG)
    assert alert.dedupe_key == "p1:forbidden_action:family" and alert.racket_id is None


def test_mark_evaluated_moves_the_cursor(db: sqlite3.Connection) -> None:
    ledger_row(db, "guard_violation", "alpha", NOW - timedelta(seconds=30))
    assert rules(evaluate(db, NOW, CFG)) == ["forbidden_action"]
    mark_evaluated(db, NOW + timedelta(minutes=5))
    assert evaluate(db, NOW + timedelta(minutes=5), CFG) == []
    row = db.execute("SELECT value FROM family WHERE key = 'p1_last_eval'").fetchone()
    assert row[0] == "2026-09-24T12:05:00.000Z"


def _hit(conn: sqlite3.Connection, hid: str, denials: int, ended: datetime, raw: str | None = None):
    result = raw if raw is not None else json.dumps({"permission_denials": [{}] * denials})
    conn.execute(
        "INSERT INTO hits (id, racket_id, role, crew, model, status, ended_at, result) "
        "VALUES (?, 'alpha', 'capo', 'local', 'm', 'failed', ?, ?)",
        (hid, iso(ended), result),
    )


def test_denied_tool_loop_in_a_hit(db: sqlite3.Connection) -> None:
    racket(db)
    family(db, "p1_last_eval", iso(NOW - timedelta(minutes=1)))
    _hit(db, "h1", 5, NOW - timedelta(seconds=20))
    [alert] = evaluate(db, NOW, CFG)
    assert alert.dedupe_key == "p1:forbidden_action:alpha"


def test_few_denials_old_hits_and_bad_json_are_quiet(db: sqlite3.Connection) -> None:
    racket(db)
    family(db, "p1_last_eval", iso(NOW - timedelta(minutes=1)))
    _hit(db, "h1", 4, NOW - timedelta(seconds=20))
    _hit(db, "h2", 9, NOW - timedelta(hours=2))
    _hit(db, "h3", 0, NOW - timedelta(seconds=20), raw="not json")
    _hit(db, "h4", 0, NOW - timedelta(seconds=20), raw='["a list"]')
    assert evaluate(db, NOW, CFG) == []


# --- Omertà ------------------------------------------------------------------------------


def test_omerta_finding_wakes(db: sqlite3.Connection) -> None:
    family(db, "p1_last_eval", iso(NOW - timedelta(minutes=1)))
    ledger_row(db, "omerta_finding", "alpha", NOW - timedelta(seconds=5), '{"match": "AKIA..."}')
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key, alert.wake) == ("omerta", "p1:omerta:alpha", True)
    assert "AKIA" not in alert.text


def test_old_omerta_finding_is_quiet(db: sqlite3.Connection) -> None:
    family(db, "p1_last_eval", iso(NOW - timedelta(minutes=1)))
    ledger_row(db, "omerta_finding", "alpha", NOW - timedelta(hours=1))
    assert evaluate(db, NOW, CFG) == []


# --- the Bank ----------------------------------------------------------------------------


def test_bank_closed_with_p1_work(db: sqlite3.Connection) -> None:
    racket(db, "alpha")
    racket(db, "beta", priority="P2")
    job(db, "j1", "alpha")
    job(db, "j2", "beta")
    family(db, "bank", "closed")
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key, alert.racket_id) == (
        "bank_closed",
        "p1:bank_closed",
        None,
    )
    assert "alpha" in alert.text and "beta" not in alert.text


@pytest.mark.parametrize(("bank", "job_status"), [("open", "ready"), ("closed", "done")])
def test_bank_not_firing(db: sqlite3.Connection, bank: str, job_status: str) -> None:
    racket(db)
    job(db, "j1", status=job_status)
    family(db, "bank", bank)
    assert evaluate(db, NOW, CFG) == []


def test_bank_missing_key_is_open(db: sqlite3.Connection) -> None:
    racket(db)
    job(db, "j1")
    assert evaluate(db, NOW, CFG) == []


# --- deadlines ---------------------------------------------------------------------------


def test_deadline_at_risk(db: sqlite3.Connection) -> None:
    racket(db, deadline="2026-09-25")  # end of tomorrow: 36 h away
    job(db, "j1")
    [alert] = evaluate(db, NOW, CFG)
    assert (alert.rule, alert.dedupe_key) == ("deadline", "p1:deadline:alpha:2026-09-24")
    assert "in 36 h" in alert.text and "1 open jobs" in alert.text


def test_deadline_passed_still_fires(db: sqlite3.Connection) -> None:
    racket(db, deadline="2026-09-20")
    job(db, "j1")
    [alert] = evaluate(db, NOW, CFG)
    assert "passed" in alert.text


@pytest.mark.parametrize(
    ("deadline", "priority", "job_status"),
    [("2026-09-30", "P1", "ready"), ("2026-09-25", "P2", "ready"), ("2026-09-25", "P1", "done")],
)
def test_deadline_not_firing(db: sqlite3.Connection, deadline: str, priority: str, job_status):
    racket(db, deadline=deadline, priority=priority)
    job(db, "j1", status=job_status)
    assert evaluate(db, NOW, CFG) == []


def _wire(conn: sqlite3.Connection, key: str, status: str, at: datetime) -> None:
    conn.execute(
        "INSERT INTO wires (id, level, channel, dedupe_key, message, status, created_at) "
        "VALUES (?, 'P1', 'imessage', ?, 'm', ?, ?)",
        (f"w-{key}-{status}-{at.timestamp()}", key, status, iso(at)),
    )


def test_deadline_fires_once_per_day(db: sqlite3.Connection) -> None:
    racket(db, deadline="2026-09-25")
    job(db, "j1")
    [alert] = evaluate(db, NOW, CFG)
    _wire(db, alert.dedupe_key, "failed", NOW)
    assert rules(evaluate(db, NOW, CFG)) == ["deadline"]  # a failed send doesn't count
    _wire(db, alert.dedupe_key, "sent", NOW)
    # Later the same day (beyond the sender's 6 h window): still quiet.
    assert evaluate(db, NOW + timedelta(hours=11), CFG) == []
    [tomorrow] = evaluate(db, NOW + timedelta(hours=13), CFG)
    assert tomorrow.dedupe_key == "p1:deadline:alpha:2026-09-25"


# --- keys --------------------------------------------------------------------------------


def test_dedupe_keys_are_stable_across_evaluations(db: sqlite3.Connection) -> None:
    racket(db, deadline="2026-09-25")
    job(db, "j1")
    job(db, "j2", status="failed", critical=1, crew_used="claude")
    sitdown(db, "s1", "alpha", age_h=6)
    family(db, "bank", "closed")
    ledger_row(db, "omerta_finding", "alpha", NOW - timedelta(seconds=5))
    first = [a.dedupe_key for a in evaluate(db, NOW, CFG)]
    ledger_row(db, "omerta_finding", "alpha", NOW + timedelta(seconds=20))
    second = [a.dedupe_key for a in evaluate(db, NOW + timedelta(seconds=30), CFG)]
    assert first == second
    assert set(first) == {
        "p1:sitdown:s1",
        "p1:critical_job:j2",
        "p1:omerta:alpha",
        "p1:bank_closed",
        "p1:deadline:alpha:2026-09-24",
    }


def test_thresholds_are_configurable(db: sqlite3.Connection) -> None:
    racket(db)
    sitdown(db, "s1", "alpha", age_h=2)
    assert evaluate(db, NOW, CFG) == []
    assert rules(evaluate(db, NOW, P1Config(sitdown_open_hours=1))) == ["sitdown"]


def test_naive_now_is_utc(db: sqlite3.Connection) -> None:
    racket(db)
    sitdown(db, "s1", "alpha", age_h=5)
    assert rules(evaluate(db, NOW.replace(tzinfo=None), CFG)) == ["sitdown"]


# --- paused rackets are silent (D-033) ---------------------------------------------------


def test_paused_racket_raises_no_work_alerts(db: sqlite3.Connection) -> None:
    racket(db, status="paused", deadline=(NOW + timedelta(hours=2)).date().isoformat())
    sitdown(db, "s1", "alpha", age_h=9)
    job(db, "j1", status="failed", critical=1, crew_used="claude")
    family(db, "bank", "closed")
    assert evaluate(db, NOW, CFG) == []


def test_paused_racket_still_reports_a_secret(db: sqlite3.Connection) -> None:
    racket(db, status="paused")
    ledger_row(db, "omerta_finding", "alpha", NOW - timedelta(seconds=5), '{"match": "AKIA..."}')
    assert rules(evaluate(db, NOW, CFG)) == ["omerta"]


def test_only_deny_list_denials_count_as_forbidden(db: sqlite3.Connection) -> None:
    """D-044: a hit whose denied commands were merely not on the allow list is no alarm."""
    racket(db, priority="P3")
    for hid, forbidden in (("h1", 0), ("h2", 6)):
        db.execute(
            "INSERT INTO hits (id, role, racket_id, model, status, started_at, ended_at, result) "
            "VALUES (?, 'capo', 'alpha', 'm', 'succeeded', ?, ?, ?)",
            (
                hid,
                iso(NOW - timedelta(seconds=20)),
                iso(NOW - timedelta(seconds=5)),
                json.dumps({"permission_denials": [{}] * 6, "forbidden_denials": forbidden}),
            ),
        )
    [alert] = evaluate(db, NOW, CFG)
    assert alert.rule == "forbidden_action" and "1x" in alert.text
