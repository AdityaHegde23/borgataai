"""Commit hygiene: conventional subjects, no merges, the job branch."""

from __future__ import annotations

from pathlib import Path

import pytest

from borgata.vetting.hygiene import SUBJECT, CommitHygieneStep
from tests.vetting_fixtures import commit, context, git, new_turf


def _run(turf: Path, **fields: object) -> tuple[bool, str]:
    result = CommitHygieneStep().run(turf, context(turf, "commit_hygiene", **fields))
    return result.passed, result.output


def test_clean_commits_pass(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat(api): add endpoint", {"a.py": "a\n"})
    commit(turf, "test: cover endpoint", {"t.py": "t\n"})
    passed, output = _run(turf)
    assert passed, output


def test_unconventional_subject_fails(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: fine", {"a.py": "a\n"})
    commit(turf, "Fixed stuff", {"b.py": "b\n"})
    passed, output = _run(turf)
    assert not passed
    assert "'Fixed stuff'" in output


def test_merge_commits_fail(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: branch work", {"a.py": "a\n"})
    git(turf, "checkout", "-q", "-b", "side", "main")
    commit(turf, "feat: side work", {"b.py": "b\n"})
    git(turf, "checkout", "-q", "agent/job-1")
    git(turf, "merge", "-q", "--no-ff", "-m", "chore: merge side", "side")
    passed, output = _run(turf)
    assert not passed
    assert "merge commit" in output


def test_branch_must_carry_the_racket_prefix(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"a.py": "a\n"})
    passed, output = _run(turf, branch_prefix="bot/")
    assert not passed
    assert "does not start with 'bot/'" in output


def test_turf_must_be_on_the_expected_job_branch(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"a.py": "a\n"})
    passed, output = _run(turf, branch="agent/job-2")
    assert not passed
    assert "expected the job branch 'agent/job-2'" in output


def test_detached_head_fails(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"a.py": "a\n"})
    git(turf, "checkout", "-q", "--detach")
    assert not _run(turf)[0]


def test_no_commits_fails(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    passed, output = _run(turf)
    assert not passed
    assert "no commits" in output


@pytest.mark.parametrize(
    ("subject", "ok"),
    [
        ("feat: add x", True),
        ("fix(scope): y", True),
        ("revert: z", True),
        ("style(ui/button): tidy", True),
        ("feature: x", False),
        ("feat:x", False),
        ("feat(): x", False),
        ("feat(a b): x", False),
        ("Feat: x", False),
        ("feat:  ", False),
        ("feat!: breaking", False),
    ],
)
def test_subject_pattern(subject: str, ok: bool) -> None:
    assert bool(SUBJECT.match(subject)) is ok
