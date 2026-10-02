"""Borgata's own merge into a work branch, and when it must wait for Don (D-042)."""

from __future__ import annotations

import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from borgata import automerge, branches
from borgata.capo import turf
from borgata.models import Job, Racket

GIT = ["-c", "user.name=t", "-c", "user.email=t@t"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *GIT, *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _racket(tmp_path: Path, **git: object) -> Racket:
    repo = tmp_path / "shop"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("one\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    settings = {"git": {"base_branch": "main", "branch_prefix": "agent/", **git}}
    return Racket(
        id="shop",
        name="Shop",
        trade="generic",
        front="local",
        racket_path=repo,
        context_path=".borgata/context.md",
        rules_path=".borgata/rules.md",
        dossier_path=repo / ".borgata" / "dossier",
        settings=settings,
    )


def _job(**kw: object) -> Job:
    return replace(Job(id="j-1", racket_id="shop", title="Two"), **kw)  # type: ignore[arg-type]


def _work_on(racket: Racket, job: Job, tmp_path: Path) -> turf.Turf:
    t = turf.create(racket, job, tmp_path / "turf")
    (t.path / "a.txt").write_text("two\n")
    _git(t.path, "commit", "-qam", "feat: two")
    return t


@pytest.mark.parametrize(
    ("git", "job", "target", "why"),
    [
        ({}, {}, "dev", "Wait for me"),
        ({"auto_merge": True}, {}, "main", "protected"),
        ({"auto_merge": True}, {}, "master", "protected"),
        ({"auto_merge": True, "base_branch": "trunk"}, {}, "trunk", "protected"),
        ({"auto_merge": True}, {"critical": True}, "dev", "critical"),
        ({"auto_merge": True}, {}, "dev", None),
    ],
)
def test_when_borgata_may_merge(
    tmp_path: Path, git: dict[str, object], job: dict[str, object], target: str, why: str | None
) -> None:
    racket = _racket(tmp_path, **git)
    reason = branches.why_wait(racket, _job(**job), target)
    assert (reason is None) if why is None else (why in str(reason))
    if git.get("auto_merge") and why is None:
        hosted = replace(racket, front="github")
        assert "git host" in str(branches.why_wait(hosted, _job(**job), target))


def test_work_branch_is_created_and_used(tmp_path: Path) -> None:
    racket = _racket(tmp_path, work_branch="dev")
    t = _work_on(racket, _job(), tmp_path)
    assert t.base == "dev" and _git(racket.racket_path, "rev-parse", "--verify", "dev")
    own = _work_on(racket, _job(id="j-2", target_branch="release/1"), tmp_path)
    assert own.base == "release/1"  # a task's own target wins


def test_auto_merge_into_the_work_branch(db: sqlite3.Connection, tmp_path: Path) -> None:
    racket = _racket(tmp_path, work_branch="dev", auto_merge=True)
    db.execute(
        "INSERT INTO rackets (id, name, trade, front, blessed, status, priority, racket_path, "
        "context_path, rules_path, dossier_path, created_at, updated_at) VALUES ('shop', 'Shop', "
        "'generic', 'local', 1, 'active', 'P3', ?, 'c', 'r', 'd', 'x', 'x')",
        (str(racket.racket_path),),
    )
    db.execute(
        "INSERT INTO jobs (id, racket_id, title, source, status, created_at, updated_at) "
        "VALUES ('j-1', 'shop', 'Two', 'don', 'in_review', 'x', 'x')"
    )
    t = _work_on(racket, _job(), tmp_path)
    out = automerge.try_merge(
        db, racket, _job(), branch=t.branch, target="dev", turf_root=tmp_path / "turf"
    )
    assert out.merged, out.detail
    repo = racket.racket_path
    assert _git(repo, "show", "dev:a.txt") == "two"
    assert _git(repo, "show", "main:a.txt") == "one"  # main untouched
    assert _git(repo, "branch", "--show-current") == "main"  # Don's checkout untouched
    assert db.execute("SELECT status FROM jobs").fetchone()[0] == "done"
    assert "_merge-" not in _git(repo, "worktree", "list")


def test_auto_merge_waits_if_the_work_branch_is_checked_out(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    racket = _racket(tmp_path, work_branch="dev", auto_merge=True)
    t = _work_on(racket, _job(), tmp_path)
    _git(racket.racket_path, "checkout", "-q", "dev")
    out = automerge.try_merge(
        db, racket, _job(), branch=t.branch, target="dev", turf_root=tmp_path / "turf"
    )
    assert not out.merged and "checked out" in out.detail


def test_branch_names() -> None:
    for good in ("dev", "release/1.2", "feature/x_y-z"):
        assert branches.valid(good)
    for bad in ("", "-x", "a..b", "a//b", "a/", "x.lock", "a b", "a/.b", "@{x}"):
        assert not branches.valid(bad)
