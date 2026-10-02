"""Phase 3 acceptance: the Consigliere's shell, tools, guards, interrupts and fallback.

A scripted model stands in for the LLM; a fake `claude` for Capos; a recording front for
the git host. Vetting (gitleaks, scope, commit hygiene) runs for real.
"""

from __future__ import annotations

import pytest

from borgata.capo.dispatcher import run_hit
from borgata.consigliere.runner import TickOutcome, run_tick
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db import sitdowns as sitdowns_repo
from borgata.db.tx import transaction
from borgata.dossier import racket_namespace
from borgata.dossier.tools import DossierTools
from borgata.recruiter import enlist, survey
from tests.conftest import Family, MakeRepo, pushing
from tests.fakes import FakeFront, Script, call, fake_registry
from tests.vetting_fixtures import FAKE_KEY

REG = fake_registry()


@pytest.fixture(autouse=True)
def _reset_front() -> None:
    FakeFront.opened.clear()


def tick(family: Family, model: Script | None, *, fallback: bool = False) -> TickOutcome:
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
    return run_tick(family.db, family.settings, REG, hit_id, model=model, fallback=fallback)


def run_queued_capo(family: Family) -> str:
    [hit] = [h for h in hits_repo.with_status(family.db, "queued") if h.role == "capo"]
    hits_repo.claim_start(family.db, hit.id)
    run_hit(family.db, family.settings, REG, hit.id)
    return hit.id


def tool_results(model: Script) -> list[str]:
    return [str(m.content) for m in model.seen[-1] if m.type == "tool"]


def job_status(family: Family, job_id: str) -> str:
    job = jobs_repo.get(family.db, job_id)
    assert job is not None
    return job.status


# ------------------------------------------------------------------ end to end


def test_job_to_capo_to_vetting_to_pr(family: Family) -> None:
    job = family.job(title="Add capo output", description="write capo_output.txt")
    first = Script(
        call(
            "send_capo",
            job_id=job.id,
            contract="Write capo_output.txt.",
            allowed_paths=["capo_output.txt"],
        ),
        call("end_tick", summary="sent"),
    )
    out = tick(family, first)
    assert out.status == "finished"  # D-043: sending a Capo doesn't pause the racket
    assert "Carry on" in tool_results(first)[0]
    assert job_status(family, job.id) == "in_progress"

    capo_hit = run_queued_capo(family)
    assert job_status(family, job.id) == "vetting"

    second = Script(
        call("open_pr", job_id=job.id, title="Add capo output", body="Done."),
        call("end_tick", summary="PR open"),
    )
    out = tick(family, second)
    assert out.status == "finished"
    # The agent saw the Capo result at muster, with vetting run by code, not by itself.
    brief = str(second.seen[0][1].content)
    assert capo_hit in brief and "vetting passed; opened" in brief  # D-048: no agent step
    assert job_status(family, job.id) == "in_review"
    assert FakeFront.opened and FakeFront.opened[0]["branch"] == f"agent/{job.id}"
    actions = {r["action"] for r in family.db.execute("SELECT action FROM ledger")}
    assert {"tool:send_capo", "tool:open_pr", "vetting_report", "pr_opened"} <= actions
    # Capo learnings were kept in the dossier by code.
    learned = family.db.execute(
        "SELECT value FROM dossier WHERE namespace = 'racket:demo' AND key = 'capo_learnings'"
    ).fetchone()
    assert learned and "tests live in tests/" in learned["value"]
    assert family.db.execute("SELECT COUNT(*) FROM hits WHERE role='capo'").fetchone()[0] == 1
    third = Script(call("end_tick", summary="s"))
    tick(family, third)
    assert "Capo results since" not in str(third.seen[0][1].content)  # reviewed once only


def test_independent_jobs_start_side_by_side_and_chains_wait(family: Family) -> None:
    """D-043: two independent jobs both start in one tick; a dependent one waits."""
    from borgata.db import chains

    a, b = family.job(title="A"), family.job(title="B")
    c = family.job(title="C")
    chains.add_deps(family.db, c.id, "demo", [f"#{a.seq}"])
    model = Script(
        call("send_capo", job_id=a.id, contract="do a", crew="claude"),
        call("send_capo", job_id=b.id, contract="do b", crew="claude"),
        call("send_capo", job_id=c.id, contract="do c", crew="claude"),
        call("send_capo", job_id=a.id, contract="again", crew="claude"),
        call("end_tick", summary="s"),
    )
    tick(family, model)
    results = tool_results(model)
    assert "sent for" in results[0] and "sent for" in results[1]
    assert f"waits on #{a.seq}" in results[2]
    assert "already has a Capo" in results[3]
    assert "Ready to start now" in str(model.seen[0][1].content)


def test_sitdown_pauses_and_resumes_with_dons_answer(family: Family) -> None:
    job = family.job()
    out = tick(
        family,
        Script(
            call(
                "call_sitdown",
                question="Which table?",
                options=["a", "b"],
                job_id=job.id,
                urgency="high",
            )
        ),
    )
    assert out.status == "waiting" and "sitdown" in out.detail
    assert job_status(family, job.id) == "sitdown"
    [sd] = sitdowns_repo.open_for_racket(family.db, "demo")
    kick = family.db.execute("SELECT kind, urgency, summary FROM kickups").fetchone()
    assert (kick["kind"], kick["urgency"]) == ("sitdown_required", "high")
    assert "Which table" not in kick["summary"]  # the Underboss never sees the details

    assert tick(family, Script()).status == "waiting"  # not answered yet
    family.db.execute(
        "UPDATE sitdowns SET status='answered', answer='table b' WHERE id=?", (sd.id,)
    )
    resumed = Script(call("end_tick", summary="noted"))
    assert tick(family, resumed).status == "finished"
    assert "Don answered: table b" in tool_results(resumed)[0]
    assert job_status(family, job.id) == "ready"


# ------------------------------------------------------------------ guards


def test_dont_ask_don_twice(family: Family) -> None:
    """D-034: an open sit-down on the job (or racket-wide) refuses a new one."""
    job = family.job()
    sitdowns_repo.create(
        family.db,
        racket_id="demo",
        job_id=job.id,
        thread_id="demo",
        question="Which table?",
        options=[],
        context=None,
        urgency="normal",
    )
    model = Script(
        call("call_sitdown", question="Which table, again?", job_id=job.id),
        call("end_tick", summary="waiting for Don"),
    )
    tick(family, model)
    assert "hasn't answered" in tool_results(model)[0]
    assert len(sitdowns_repo.open_for_racket(family.db, "demo")) == 1


def test_no_pr_when_vetting_fails(family: Family) -> None:
    family.mode("badcommit")  # breaks commit hygiene
    job = family.job()
    tick(family, Script(call("send_capo", job_id=job.id, contract="do it")))
    run_queued_capo(family)
    model = Script(
        call("open_pr", job_id=job.id, title="x", body="y"), call("end_tick", summary="s")
    )
    tick(family, model)
    results = tool_results(model)
    assert "not passed" in str(model.seen[0][1].content)  # reviewed at muster
    assert results[0].startswith("refused:")
    assert job_status(family, job.id) == "failed" and FakeFront.opened == []


def test_no_pr_if_the_branch_moved_after_vetting(family: Family) -> None:
    import subprocess

    job = family.job()
    tick(family, Script(call("send_capo", job_id=job.id, contract="do it")))
    hit_id = run_queued_capo(family)
    tick(family, Script(call("end_tick", summary="later")))  # resume: vetting runs
    hit = hits_repo.get(family.db, hit_id)
    assert hit is not None and hit.turf_path
    git = ["git", "-C", hit.turf_path, "-c", "user.name=x", "-c", "user.email=x@x"]
    assert job_status(family, job.id) == "in_review"  # D-048: opened in code after vetting
    family.db.execute("UPDATE jobs SET status = 'vetting' WHERE id = ?", (job.id,))
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "feat: sneaky"], check=True)
    model = Script(call("open_pr", job_id=job.id, title="x", body="y"))
    tick(family, model)
    assert "moved since vetting" in tool_results(model)[0]


def test_crew_floor_cant_be_undercut(family: Family) -> None:
    family.db.execute("UPDATE rackets SET priority = 'P1'")
    job = family.job()
    tick(family, Script(call("send_capo", job_id=job.id, contract="do it", crew="local")))
    [hit] = hits_repo.with_status(family.db, "queued")
    assert hit.crew == "claude"


def test_cant_reach_another_racket(family: Family, make_repo: MakeRepo) -> None:
    other = make_repo("other")
    racket = enlist(family.db, pushing(survey(other)), REG)
    rackets_repo.set_blessed(family.db, racket.id, True)
    foreign = jobs_repo.create(family.db, racket.id, "not yours")
    DossierTools(
        family.db, racket_namespace(racket.id), racket.dossier_path, lambda t: [], actor="test"
    ).update_page(
        "secret-plan", "# Plan\n\nzebra launch", ["raw/x"], kind="decision", summary="plan"
    )
    model = Script(
        call("read_job", job_id=foreign.id),
        call("send_capo", job_id=foreign.id, contract="x"),
        call("read_repo", path="../other/README.md"),
        call("search_dossier", query="zebra"),
        call("end_tick", summary="s"),
    )
    tick(family, model)
    results = tool_results(model)
    assert results[0].startswith("refused:") and "no job" in results[0]
    assert results[1].startswith("refused:")
    assert results[2].startswith("refused:")
    assert "zebra" not in results[3] and "secret-plan" not in results[3]


def test_contracts_with_secrets_are_refused(family: Family) -> None:
    job = family.job()
    contract = f"Deploy with\naws_access_key_id = {FAKE_KEY}\n"
    model = Script(
        call("send_capo", job_id=job.id, contract=contract), call("end_tick", summary="s")
    )
    tick(family, model)
    assert "Omertà" in tool_results(model)[0]
    assert family.db.execute("SELECT COUNT(*) FROM hits WHERE role='capo'").fetchone()[0] == 0


def test_bad_arguments_are_rejected_before_running(family: Family) -> None:
    model = Script(call("create_job", title="x", priority=99), call("end_tick", summary="s"))
    tick(family, model)
    assert "bad arguments" in tool_results(model)[0]


def test_step_budget_ends_the_tick(family: Family) -> None:
    family.db.execute(
        "UPDATE rackets SET settings = json_set(settings, '$.limits.consigliere_steps_per_tick', 2)"
    )
    model = Script(*(call("list_jobs") for _ in range(5)))
    out = tick(family, model)
    assert out.status == "finished"
    steps = family.db.execute(
        "SELECT COUNT(*) FROM ledger WHERE action = 'tool:list_jobs'"
    ).fetchone()[0]
    assert steps == 2


def test_dossier_writes_go_through_guards(family: Family) -> None:
    model = Script(
        call(
            "update_page",
            page="context",
            content="# Context\n\nWe sell tea. See [[glossary]].",
            sources=["raw/brief.md"],
            kind="context",
            summary="what the racket is for",
        ),
        call(
            "update_page",
            page="../escape",
            content="x",
            sources=["raw/x"],
            kind="gotcha",
            summary="x",
        ),
        call("set_fact", key="focus", value={"job": "none"}),
        call("end_tick", summary="s"),
    )
    tick(family, model)
    results = tool_results(model)
    assert results[0].startswith("updated context") and "glossary" in results[0]  # fixture seeds it
    assert results[1].startswith("refused:")
    assert results[2] == "fact focus set"
    index = (family.repo / ".borgata" / "dossier" / "wiki" / "index.md").read_text()
    assert "[[context]]" in index


def test_every_tick_leaves_a_kickup(family: Family) -> None:
    tick(family, Script(call("end_tick", summary="nothing new")))
    kick = family.db.execute("SELECT kind, summary FROM kickups").fetchone()
    assert (kick["kind"], kick["summary"]) == ("progress", "nothing new")


# ------------------------------------------------------------------ fallback


def test_garbage_twice_falls_back_to_the_fixed_policy(family: Family) -> None:
    from langchain_core.messages import AIMessage

    job = family.job(description="write capo_output.txt")
    garbage = Script(AIMessage("I think we should..."), call("no_such_tool"))
    out = tick(family, garbage)
    assert out.status == "finished" and "sent for" in out.detail  # the fallback sent a Capo
    assert (
        family.db.execute(
            "SELECT COUNT(*) FROM ledger WHERE action = 'consigliere_invalid_calls'"
        ).fetchone()[0]
        == 1
    )
    run_queued_capo(family)
    out = tick(family, Script(), fallback=True)  # muster reviews it and opens the PR (D-048)
    assert out.status == "finished"
    assert job_status(family, job.id) == "in_review"
    kinds = [r["kind"] for r in family.db.execute("SELECT kind FROM kickups")]
    assert "risk" in kinds


def test_model_down_falls_back(family: Family) -> None:
    job = family.job()
    out = tick(family, Script(ConnectionError("ollama unreachable")))
    assert out.status == "finished" and "sent for" in out.detail
    assert job_status(family, job.id) == "in_progress"
    assert (
        family.db.execute(
            "SELECT COUNT(*) FROM ledger WHERE action = 'consigliere_model_error'"
        ).fetchone()[0]
        == 1
    )


# ------------------------------------------------------------------ D-038


def _onboarding(family: Family) -> str:
    from borgata.recruiter import onboarding_job

    with transaction(family.db):
        job_id = onboarding_job(family.db, "demo")
    assert job_id
    return job_id


def test_onboarding_questions_never_block_the_racket(family: Family) -> None:
    job_id = _onboarding(family)
    model = Script(
        call("call_sitdown", question="1. Are prices in EUR?", job_id=job_id),
        call("end_tick", summary="wiki built"),
    )
    out = tick(family, model)
    assert out.status == "finished"  # not waiting on Don
    assert "carry on" in tool_results(model)[0]
    assert job_status(family, job_id) == "ready"  # untouched by the question
    [sd] = sitdowns_repo.open_for_racket(family.db, "demo")
    # Don answers later; the next muster delivers it once.
    family.db.execute("UPDATE sitdowns SET status='answered', answer='EUR' WHERE id=?", (sd.id,))
    first = Script(call("end_tick", summary="noted"))
    tick(family, first)
    assert "Don: EUR" in str(first.seen[0][1].content)
    again = Script(call("end_tick", summary="s"))
    tick(family, again)
    assert "Don: EUR" not in str(again.seen[0][1].content)


def test_deleted_job_is_off_limits(family: Family) -> None:
    from borgata.books import actions

    job = family.job()
    actions.delete_job(family.db, "demo", job.id)
    model = Script(
        call("send_capo", job_id=job.id, contract="do it"), call("end_tick", summary="s")
    )
    tick(family, model)
    assert "Don deleted" in tool_results(model)[0]
    jobs_repo.set_status(family.db, job.id, "ready")  # nothing revives it (migration 010)
    assert job_status(family, job.id) == "cancelled"


def test_deleting_a_job_resumes_a_tick_waiting_on_its_sitdown(family: Family) -> None:
    from borgata.books import actions

    job = family.job()
    tick(family, Script(call("call_sitdown", question="Which table?", job_id=job.id)))
    assert job_status(family, job.id) == "sitdown"
    actions.delete_job(family.db, "demo", job.id)
    resumed = Script(call("end_tick", summary="dropped"))
    assert tick(family, resumed).status == "finished"
    assert "Don deleted this task" in tool_results(resumed)[0]
    assert job_status(family, job.id) == "cancelled"


def test_dismissed_question_resumes_and_is_not_asked_again(family: Family) -> None:
    from borgata.books import actions

    job = family.job()
    tick(family, Script(call("call_sitdown", question="Which table?", job_id=job.id)))
    [sd] = sitdowns_repo.open_for_racket(family.db, "demo")
    actions.dismiss_sitdown(family.db, "demo", sd.id)
    resumed = Script(call("end_tick", summary="ok"))
    assert tick(family, resumed).status == "finished"
    assert "dismissed this question" in tool_results(resumed)[0]
    assert job_status(family, job.id) == "ready"  # the task itself lives on


def test_dismissed_onboarding_question_is_reported_once(family: Family) -> None:
    from borgata.books import actions

    job_id = _onboarding(family)
    tick(family, Script(call("call_sitdown", question="What to build first?", job_id=job_id)))
    [sd] = sitdowns_repo.open_for_racket(family.db, "demo")
    actions.dismiss_sitdown(family.db, "demo", sd.id)
    first = Script(call("end_tick", summary="s"))
    tick(family, first)
    assert "Don't ask them again" in str(first.seen[0][1].content)
    again = Script(call("end_tick", summary="s"))
    tick(family, again)
    assert "Don't ask them again" not in str(again.seen[0][1].content)


def test_drop_job_only_for_the_consiglieres_own_jobs(family: Family) -> None:
    dons = family.job()  # source 'don'
    mine = family.job(source="consigliere", title="Old plan")
    model = Script(
        call("drop_job", job_id=dons.id, reason="obsolete"),
        call("drop_job", job_id=mine.id, reason="replaced by Phase 1"),
        call("mark_blocked", job_id=dons.id, reason="obsolete after plan v0.2"),
        call("end_tick", summary="s"),
    )
    tick(family, model)
    results = tool_results(model)
    assert "only he deletes it" in results[0]
    assert job_status(family, mine.id) == "cancelled"
    assert job_status(family, dons.id) == "blocked"
    kick = family.db.execute(
        "SELECT metrics FROM kickups WHERE kind = 'blocked' ORDER BY created_at DESC"
    ).fetchone()
    assert dons.id in kick["metrics"]


def test_capo_results_reach_a_long_tick(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    """D-044: a Capo that finishes during a tick is reviewed and reported after the next tool
    call, not left in 'vetting' until the following tick."""
    from borgata.consigliere import muster

    calls = iter([[], ["#8 j-x hit h-1 succeeded: vetting passed: open_pr."]])
    monkeypatch.setattr(muster, "review_finished", lambda ctx: next(calls, []))
    model = Script(call("list_jobs"), call("end_tick", summary="s"))
    tick(family, model)
    assert "Meanwhile" in tool_results(model)[0] and "vetting passed" in tool_results(model)[0]
