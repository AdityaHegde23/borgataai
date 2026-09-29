"""#61: client-repo essentials — git identity, fresh base + rebase, changes requested,
tickets, task import. A local bare repo plays the git host (see the family fixture)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest

from borgata import gitident, importer, tickets
from borgata.capo import turf as turf_mod
from borgata.db import family as family_db
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.fronts import azure_devops, github
from borgata.plugins.protocols import PrState, TaskRef
from borgata.plugins.registry import BUILTINS, Registry
from borgata.underboss.engine.loop import Engine
from tests.conftest import Family

GIT = ["-c", "user.name=someone", "-c", "user.email=someone@example.com"]


def _set_git(family: Family, **fields: str) -> None:
    for key, value in fields.items():
        family.db.execute(
            "UPDATE rackets SET settings = json_set(settings, ?, ?) WHERE id = 'demo'",
            (f"$.git.{key}", value),
        )


def _racket(family: Family) -> Any:
    r = rackets_repo.get(family.db, "demo")
    assert r is not None
    return r


def _origin(family: Family) -> Path:
    out = subprocess.run(
        ["git", "-C", str(family.repo), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(out.stdout.strip())


def _push_upstream_commit(family: Family, tmp_path: Path, name: str, text: str) -> None:
    """Someone else pushes to the host's main after we cloned."""
    other = tmp_path / f"other-{name}"
    subprocess.run(["git", "clone", "-q", str(_origin(family)), str(other)], check=True)
    (other / name).write_text(text)
    subprocess.run(["git", "-C", str(other), *GIT, "add", name], check=True)
    subprocess.run(["git", "-C", str(other), *GIT, "commit", "-qm", f"feat: {name}"], check=True)
    subprocess.run(["git", "-C", str(other), "push", "-q", "origin", "main"], check=True)


# ------------------------------------------------------------------ git identity


def test_capo_commits_with_the_rackets_identity(family: Family) -> None:
    _set_git(family, author_name="Don Client", author_email="don@client.example")
    family.send(family.job())
    env = family.calls()[-1]["env"]
    assert (
        env["GIT_AUTHOR_NAME"] == "Don Client"
        and env["GIT_COMMITTER_EMAIL"] == "don@client.example"
    )


def test_no_identity_means_git_config(family: Family) -> None:
    family.send(family.job())
    assert "GIT_AUTHOR_NAME" not in family.calls()[-1]["env"]


@pytest.mark.parametrize(
    ("name", "email"),
    [
        ("Don", None),
        (None, "d@x.io"),
        ("Don\nEvil", "d@x.io"),
        ("Don <x>", "d@x.io"),
        ("Don", "not-an-email"),
    ],
)
def test_bad_identities_refuse(family: Family, name: str | None, email: str | None) -> None:
    fields = {k: v for k, v in (("author_name", name), ("author_email", email)) if v}
    _set_git(family, **fields)
    with pytest.raises(gitident.IdentityError):
        gitident.identity_for(_racket(family))


# ------------------------------------------------------------------ fresh base, rebase


def test_new_turf_starts_from_the_hosts_latest_base(family: Family, tmp_path: Path) -> None:
    _push_upstream_commit(family, tmp_path, "upstream.txt", "new\n")
    assert not (family.repo / "upstream.txt").exists()  # Don's checkout is untouched
    t = turf_mod.create(_racket(family), family.job(), family.settings.turf_root)
    assert (t.path / "upstream.txt").exists()


def test_behind_branch_is_rebased_and_conflicts_abort(family: Family, tmp_path: Path) -> None:
    racket = _racket(family)
    t = turf_mod.create(racket, family.job(), family.settings.turf_root)
    (t.path / "mine.txt").write_text("mine\n")
    subprocess.run(["git", "-C", str(t.path), *GIT, "add", "mine.txt"], check=True)
    subprocess.run(["git", "-C", str(t.path), *GIT, "commit", "-qm", "feat: mine"], check=True)
    _push_upstream_commit(family, tmp_path, "theirs.txt", "theirs\n")
    turf_mod.fetch_base(family.repo, "main")
    assert turf_mod.behind(t)
    result = turf_mod.rebase(t, {})
    assert result.ok and (t.path / "theirs.txt").exists() and not turf_mod.behind(t)

    # A conflicting upstream change: the rebase is aborted and the branch left as it was.
    (t.path / "shared.txt").write_text("ours\n")
    subprocess.run(["git", "-C", str(t.path), *GIT, "add", "shared.txt"], check=True)
    subprocess.run(["git", "-C", str(t.path), *GIT, "commit", "-qm", "feat: ours"], check=True)
    head = turf_mod.head_sha(t)
    _push_upstream_commit(family, tmp_path, "shared.txt", "theirs\n")
    turf_mod.fetch_base(family.repo, "main")
    conflict = turf_mod.rebase(t, {})
    assert not conflict.ok and "shared.txt" in conflict.conflicts
    assert turf_mod.head_sha(t) == head
    status = subprocess.run(
        ["git", "-C", str(t.path), "status", "--porcelain"], capture_output=True, text=True
    ).stdout
    assert status.strip() == ""  # no half-done rebase left behind


# ------------------------------------------------------------------ changes requested


def test_github_changes_requested_is_read_from_the_review_decision() -> None:
    data = {
        "state": "OPEN",
        "reviewDecision": "CHANGES_REQUESTED",
        "reviews": [{"id": "r1", "state": "CHANGES_REQUESTED", "body": "use the helper"}],
        "comments": [{"body": "also rename x"}],
    }
    s = github.parse_pr_state(data)
    assert (s.state, s.review) == ("changes_requested", "r1")
    assert s.feedback and s.feedback.startswith("use the helper") and "rename x" in s.feedback
    assert github.parse_pr_state({"state": "MERGED"}).state == "merged"
    assert github.parse_pr_state({"state": "OPEN", "reviewDecision": "APPROVED"}).state == "open"


def test_azure_waiting_for_author_is_changes_requested() -> None:
    s = azure_devops.parse_pr_state(
        {
            "status": "active",
            "reviewers": [
                {"uniqueName": "lead@corp", "vote": -5},
                {"uniqueName": "x@corp", "vote": 10},
            ],
        }
    )
    assert s.state == "changes_requested" and "lead@corp" in (s.feedback or "")
    assert azure_devops.parse_pr_state({"status": "completed"}).state == "merged"


class StatefulFront:
    name = "github"
    state: ClassVar[PrState] = PrState("open")
    tasks: ClassVar[list[TaskRef]] = []

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        return "https://example.test/pr/1"

    def pr_state(self, pr_url: str) -> PrState:
        return StatefulFront.state

    def list_tasks(self, repo: Path, label: str) -> list[TaskRef]:
        return list(StatefulFront.tasks)


def _registry() -> Registry:
    builtins = {k: dict(v) for k, v in BUILTINS.items()}
    builtins["fronts"]["github"] = "tests.test_client_repos:StatefulFront"
    return Registry(builtins=builtins)  # type: ignore[arg-type]


def _engine(family: Family, now: datetime) -> Engine:
    family.settings.engine.direct_dispatch = False
    e = Engine(
        family.settings,
        _registry(),
        spawn=lambda s, h: 0,
        spawn_tick=lambda s, h: 0,
        spawn_boss=lambda s, h: 0,
        clock=lambda: now,
    )
    e._reconcile = lambda *a: None  # type: ignore[method-assign]
    return e


def test_changes_requested_sends_the_job_back_once_and_keeps_the_pr(family: Family) -> None:
    job = family.job()
    family.db.execute(
        "UPDATE jobs SET status='in_review', pr_url='https://example.test/pr/1' WHERE id=?",
        (job.id,),
    )
    StatefulFront.state = PrState("changes_requested", "use the helper", "r1")
    now = datetime.now(UTC)
    _engine(family, now).tick(family.db)
    after = jobs_repo.get(family.db, job.id)
    assert after is not None and after.status == "ready" and after.pr_url
    assert family_db.get(family.db, f"pr_feedback:{job.id}") == "use the helper"
    # The same review doesn't send it back again after the Capo re-pushes.
    family.db.execute("UPDATE jobs SET status='in_review' WHERE id=?", (job.id,))
    _engine(family, now + timedelta(minutes=11)).tick(family.db)
    again = jobs_repo.get(family.db, job.id)
    assert again is not None and again.status == "in_review"
    actions = [r["action"] for r in family.db.execute("SELECT action FROM ledger")]
    assert actions.count("pr_changes_requested") == 1


# ------------------------------------------------------------------ tickets


def test_tickets_shape_branches_and_titles(family: Family) -> None:
    job = jobs_repo.create(family.db, "demo", "Export", ticket="PROJ-123")
    assert turf_mod.branch_for(_racket(family), job) == f"agent/proj-123-{job.id}"
    assert tickets.pr_title("PROJ-123", "Export") == "[PROJ-123] Export"
    assert tickets.pr_title("PROJ-123", "[PROJ-123] Export") == "[PROJ-123] Export"
    assert tickets.slug("#45") == "45"
    for bad in ("../x", "a b", "x" * 60, "PROJ..1"):
        with pytest.raises(tickets.TicketError):
            jobs_repo.create(family.db, "demo", "x", ticket=bad)


# ------------------------------------------------------------------ task import


def _tasks() -> list[TaskRef]:
    return [
        TaskRef("#7", "Add CSV export", "Users want CSV.", "https://x/issues/7"),
        TaskRef("#8", "Fix login", "", "https://x/issues/8"),
    ]


def test_import_creates_jobs_once(family: Family) -> None:
    StatefulFront.tasks = _tasks()
    racket = _racket(family)
    first = importer.import_tasks(family.db, racket, _registry(), "borgata", actor="don")
    assert len(first) == 2
    again = importer.import_tasks(family.db, racket, _registry(), "borgata", actor="don")
    assert again == []
    job = jobs_repo.with_ticket(family.db, "demo", "#7")
    assert job is not None and "https://x/issues/7" in (job.description or "")
    assert job.source == "don"


def test_engine_imports_hourly_only_where_enabled(family: Family) -> None:
    StatefulFront.tasks = _tasks()
    now = datetime.now(UTC)
    assert _engine(family, now).tick(family.db).imported == []  # not enabled
    family.db.execute(
        "UPDATE rackets SET settings = json_set(settings, '$.import_issues', "
        "json(?)) WHERE id = 'demo'",
        (json.dumps({"label": "borgata"}),),
    )
    family.db.execute("DELETE FROM family WHERE key = 'tasks_imported_at'")
    assert len(_engine(family, now).tick(family.db).imported) == 2
    StatefulFront.tasks = [*_tasks(), TaskRef("#9", "New one")]
    assert _engine(family, now + timedelta(minutes=30)).tick(family.db).imported == []
    assert len(_engine(family, now + timedelta(minutes=61)).tick(family.db).imported) == 1


def test_open_pr_rebases_a_stale_branch_and_revets(family: Family, tmp_path: Path) -> None:
    """The Consigliere's PR: the host moved on while the Capo worked; the branch is rebased
    onto the fresh base, vetted again on the new HEAD, and the PR carries the ticket."""
    from borgata.capo.dispatcher import run_hit
    from borgata.consigliere.runner import run_tick
    from borgata.db import hits as hits_repo
    from borgata.db.tx import transaction
    from tests.fakes import FakeFront, Script, call, fake_registry

    reg = fake_registry()
    FakeFront.opened.clear()
    job = jobs_repo.create(family.db, "demo", "Add capo output", ticket="PROJ-9")

    def tick(model: Script) -> None:
        with transaction(family.db):
            hit_id = hits_repo.create(
                family.db,
                role="consigliere",
                model="s",
                racket_id="demo",
                job_id=None,
                crew="local",
            )
            hits_repo.claim_start(family.db, hit_id)
        run_tick(family.db, family.settings, reg, hit_id, model=model)

    tick(Script(call("send_capo", job_id=job.id, contract="write capo_output.txt")))
    [capo] = [h for h in hits_repo.with_status(family.db, "queued") if h.role == "capo"]
    hits_repo.claim_start(family.db, capo.id)
    run_hit(family.db, family.settings, reg, capo.id)
    _push_upstream_commit(family, tmp_path, "upstream.txt", "moved on\n")
    tick(
        Script(
            call("open_pr", job_id=job.id, title="Add capo output", body="done"),
            call("end_tick", summary="s"),
        )
    )
    assert FakeFront.opened and FakeFront.opened[-1]["title"] == "[PROJ-9] Add capo output"
    assert FakeFront.opened[-1]["branch"] == f"agent/proj-9-{job.id}"
    hit = hits_repo.get(family.db, capo.id)
    assert hit is not None and hit.turf_path and (Path(hit.turf_path) / "upstream.txt").exists()
    actions = [r["action"] for r in family.db.execute("SELECT action FROM ledger")]
    assert "branch_rebased" in actions and actions.count("vetting_report") >= 2
