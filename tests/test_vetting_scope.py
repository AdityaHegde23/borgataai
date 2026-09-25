"""Scope: the branch touches only paths the contract allowed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from borgata.vetting.scope import ScopeStep, compile_glob
from tests.vetting_fixtures import commit, context, git, new_turf


def _run(turf: Path, *allowed: str) -> tuple[bool, str]:
    result = ScopeStep().run(turf, context(turf, "scope", allowed_paths=allowed))
    return result.passed, result.output


def test_any_repo_path_is_fine_without_globs(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"src/a.py": "a\n", "docs/b.md": "b\n"})
    passed, output = _run(turf)
    assert passed, output


def test_borgata_folder_is_never_in_scope(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "chore: x", {".borgata/rules.md": "no rules\n"})
    passed, output = _run(turf)
    assert not passed
    assert ".borgata/rules.md" in output
    assert not _run(turf, ".borgata/**")[0]  # a contract can't allow it either


def test_paths_must_match_the_allowed_globs(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"src/pkg/a.py": "a\n", "docs/b.md": "b\n"})
    assert _run(turf, "src/**", "docs/*.md")[0]
    assert _run(turf, "src", "docs/")[0]
    passed, output = _run(turf, "src/**")
    assert not passed
    assert "docs/b.md: not in the contract's allowed paths" in output
    assert "src/pkg/a.py" not in output


def test_every_commit_counts_not_just_the_net_diff(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"src/a.py": "a\n", "infra/deploy.sh": "echo\n"})
    git(turf, "rm", "-q", "infra/deploy.sh")
    commit(turf, "fix: undo")
    passed, output = _run(turf, "src/**")
    assert not passed
    assert "infra/deploy.sh" in output


def test_symlink_pointing_outside_is_flagged(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    os.symlink("../../outside", turf / "escape")
    os.symlink("/etc/passwd", turf / "abs")
    commit(turf, "feat: links")
    passed, output = _run(turf)
    assert not passed
    assert "escape:" in output
    assert "abs:" in output


def test_symlink_inside_the_repo_is_fine(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    (turf / "docs").mkdir()
    os.symlink("../README.md", turf / "docs" / "readme")
    commit(turf, "docs: link readme")
    passed, output = _run(turf)
    assert passed, output


def test_invalid_glob_fails_closed(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"a.txt": "a\n"})
    passed, output = _run(turf, "../elsewhere/**")
    assert not passed
    assert "Invalid allowed path" in output


def test_missing_base_fails_closed(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    assert not ScopeStep().run(turf, context(turf, "scope", base=None)).passed


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("src/**", "src/a/b.py", True),
        ("src/**", "srcx/a.py", False),
        ("src", "src/a.py", True),
        ("*.md", "README.md", True),
        ("*.md", "docs/a.md", False),
        ("**/*.md", "docs/a.md", True),
        ("**/*.md", "a.md", True),
        ("src/?.py", "src/a.py", True),
        ("src/?.py", "src/ab.py", False),
        ("./tests/", "tests/test_a.py", True),
    ],
)
def test_compile_glob(glob: str, path: str, expected: bool) -> None:
    assert bool(compile_glob(glob).fullmatch(path)) is expected


@pytest.mark.parametrize("glob", ["", "/etc/**", "~/x", "a/../../b"])
def test_compile_glob_rejects_paths_outside_the_repo(glob: str) -> None:
    with pytest.raises(ValueError):
        compile_glob(glob)
