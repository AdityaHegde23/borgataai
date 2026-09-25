"""The `cmd` step: a shell command in the turf with an allowlisted environment."""

from __future__ import annotations

import shlex
import time
from pathlib import Path

import pytest

from borgata.plugins.protocols import VettingStepSpec
from borgata.vetting.cmd import CmdStep
from borgata.vetting.env import ALLOWLIST
from tests.vetting_fixtures import vetting_settings


def _run(turf: Path, cmd: str, timeout_s: float | None = None) -> tuple[bool, str]:
    result = CmdStep().run(turf, VettingStepSpec("check", "cmd", cmd, timeout_s=timeout_s))
    return result.passed, result.output


def test_exit_code_decides(tmp_path: Path) -> None:
    passed, output = _run(tmp_path, "echo all good")
    assert passed
    assert "all good" in output
    passed, output = _run(tmp_path, "echo broken >&2; exit 3")
    assert not passed
    assert "broken" in output
    assert "[exit 3]" in output


def test_runs_in_the_turf(tmp_path: Path) -> None:
    passed, output = _run(tmp_path, "pwd")
    assert passed
    assert str(tmp_path.resolve()) in output


def test_environment_is_allowlisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://localhost:11434")
    monkeypatch.setenv("GH_TOKEN", "gh-test-not-real")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-test-not-real")
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setenv("HOME", str(tmp_path))
    passed, output = _run(tmp_path, "env")
    assert passed
    names = {line.split("=", 1)[0] for line in output.splitlines() if "=" in line}
    leaks = {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "GH_TOKEN", "GITHUB_TOKEN", "GIT_DIR"}
    assert not leaks & names
    assert "not-real" not in output
    assert f"HOME={tmp_path}" in output
    # The shell may add a few of its own (PWD, SHLVL, _); nothing else from our environment.
    assert names - set(ALLOWLIST) <= {"PWD", "OLDPWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING"}


def test_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "survived"
    started = time.monotonic()
    # The child fires well after the 0.5 s timeout so a loaded machine can't race the kill.
    cmd = f"(sleep 3; touch {shlex.quote(str(marker))}) & sleep 30"
    passed, output = _run(tmp_path, cmd, timeout_s=0.5)
    assert not passed
    assert "timed out after 0.5s" in output
    assert time.monotonic() - started < 10
    time.sleep(3.5)
    assert not marker.exists()


def test_family_default_timeout_applies(tmp_path: Path) -> None:
    step = CmdStep(vetting_settings(cmd_timeout_min=0.01))
    result = step.run(tmp_path, VettingStepSpec("slow", "cmd", "sleep 5"))
    assert not result.passed
    assert "timed out" in result.output


def test_missing_command_fails(tmp_path: Path) -> None:
    assert not CmdStep().run(tmp_path, VettingStepSpec("empty", "cmd", None)).passed
    assert not _run(tmp_path, "   ")[0]
