"""Phase 5 acceptance: a deliberately failing job retries locally, escalates to Claude, then
blocks and calls a sit-down — each step visible on the Books. Plus the escalation rules."""

from __future__ import annotations

from fastapi.testclient import TestClient

from borgata.books.app import create_app
from borgata.capo import escalation
from borgata.capo.dispatcher import run_hit
from borgata.consigliere.runner import run_tick
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import sitdowns as sitdowns_repo
from borgata.db.tx import transaction
from tests.conftest import Family
from tests.fakes import fake_registry

REG = fake_registry()


def _tick(family: Family) -> str:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db,
            role="consigliere",
            model="fallback",
            racket_id="demo",
            job_id=None,
            crew="local",
        )
        hits_repo.claim_start(family.db, hit_id)
    return run_tick(family.db, family.settings, REG, hit_id, fallback=True).detail


def _run_capo(family: Family) -> hits_repo.Hit:
    [hit] = [h for h in hits_repo.with_status(family.db, "queued") if h.role == "capo"]
    hits_repo.claim_start(family.db, hit.id)
    run_hit(family.db, family.settings, REG, hit.id)
    done = hits_repo.get(family.db, hit.id)
    assert done is not None
    return done


def test_failing_job_retries_escalates_blocks_and_asks_don(family: Family) -> None:
    family.mode("badcommit")  # every attempt fails commit hygiene
    job = family.job(title="Price list", description="add a price list")
    crews: list[str] = []
    for _ in range(4):  # local, local, claude, claude
        _tick(family)  # sends (or retries) the job and pauses
        crews.append(_run_capo(family).crew or "")
        _tick(family)  # resumes: vetting fails; escalation decides what's next
    assert crews == ["local", "local", "claude", "claude"]

    final = jobs_repo.get(family.db, job.id)
    assert final is not None and final.status == "blocked"
    [sd] = sitdowns_repo.open_for_racket(family.db, "demo")
    assert sd.job_id == job.id and "local and the Claude crew" in sd.question
    actions = [r["action"] for r in family.db.execute("SELECT action FROM ledger ORDER BY id")]
    assert actions.count("vetting_report") == 4
    assert "escalated" in actions and "escalation_exhausted" in actions
    # No fifth attempt: the dispatcher refuses until Don answers.
    assert "blocked" in _tick(family) or "nothing" in _tick(family)

    # Each step is visible on the Books: the sit-down question and every hit's crew.
    page = TestClient(create_app(family.settings), base_url="http://127.0.0.1:8765").get("/r/demo")
    assert page.status_code == 200
    assert "local and the Claude crew" in page.text
    assert page.text.count("claude") >= 2

    # Don's answer resets the count: the job may run again.
    family.db.execute(
        "UPDATE sitdowns SET status='answered', answer='use the helper', "
        "answered_at=strftime('%Y-%m-%dT%H:%M:%fZ','now', '+1 second') WHERE id=?",
        (sd.id,),
    )
    assert escalation.attempts(family.db, job.id) == escalation.Attempts(0, 0)


def test_local_retry_resumes_the_capo_session(family: Family) -> None:
    family.mode("badcommit")
    family.job()
    _tick(family)
    _run_capo(family)
    _tick(family)  # vetting fails
    _tick(family)  # retry on the same (local) crew
    _run_capo(family)
    first, second = family.calls()
    assert "--resume" not in first["argv"]
    assert second["argv"][second["argv"].index("--resume") + 1] == "sess-123"
    assert "did not pass" in second["stdin"]  # only the feedback, not the whole contract


def test_escalation_crosses_crews_cold(family: Family) -> None:
    family.mode("badcommit")
    family.db.execute(
        "UPDATE rackets SET settings = json_set(settings, '$.limits.capo_retries_local', 1)"
    )
    family.job()
    _tick(family)
    _run_capo(family)
    _tick(family)
    _tick(family)
    hit = _run_capo(family)
    assert hit.crew == "claude"
    assert "--resume" not in family.calls()[-1]["argv"]  # a new crew starts cold


def test_no_escalation_when_the_racket_forbids_it(family: Family) -> None:
    family.mode("badcommit")
    family.db.execute("UPDATE rackets SET allow_escalation = 0")
    job = family.job()
    for _ in range(2):
        _tick(family)
        assert _run_capo(family).crew == "local"
        _tick(family)
    final = jobs_repo.get(family.db, job.id)
    assert final is not None and final.status == "blocked"


def test_verdicts() -> None:
    from pathlib import Path

    from borgata.models import Racket

    r = Racket("r", "r", "generic", "github", Path("/"), "c", "r", Path("/"))
    no_esc = Racket(
        "r", "r", "generic", "github", Path("/"), "c", "r", Path("/"), allow_escalation=False
    )
    A = escalation.Attempts
    assert escalation.verdict(A(0, 0), r, 2) == "any"
    assert escalation.verdict(A(1, 0), r, 2) == "any"
    assert escalation.verdict(A(2, 0), r, 2) == "claude"
    assert escalation.verdict(A(2, 1), r, 2) == "claude"
    assert escalation.verdict(A(2, 2), r, 2) == "exhausted"
    assert escalation.verdict(A(2, 0), no_esc, 2) == "exhausted"
