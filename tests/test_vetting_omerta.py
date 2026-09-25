"""Omertà: the secret scan on a branch's commits and on text the Consigliere writes."""

from __future__ import annotations

from pathlib import Path

import pytest

from borgata.vetting.omerta import (
    Finding,
    OmertaError,
    OmertaStep,
    added_lines,
    is_clean,
    scan_text,
)
from tests.vetting_fixtures import (
    FAKE_KEY,
    commit,
    context,
    git,
    needs_gitleaks,
    new_turf,
    vetting_settings,
)

pytestmark = needs_gitleaks
MISSING = vetting_settings(gitleaks_bin="/nonexistent/gitleaks")


def test_scan_text_finds_a_planted_key_without_its_value() -> None:
    findings = scan_text(f"notes\naws_access_key_id = {FAKE_KEY}\n", settings=vetting_settings())
    assert findings == [Finding(rule_id="aws-access-token", line=2)]
    assert FAKE_KEY not in repr(findings)


def test_is_clean() -> None:
    assert is_clean("A plain contract: add a button.\n", settings=vetting_settings())
    assert not is_clean(f"key {FAKE_KEY}", settings=vetting_settings())


def test_inline_allow_comments_do_not_switch_omerta_off() -> None:
    assert not is_clean(f"key = {FAKE_KEY}  # gitleaks:allow\n", settings=vetting_settings())


def test_missing_gitleaks_fails_closed_for_text() -> None:
    with pytest.raises(OmertaError, match="gitleaks not found"):
        scan_text("hello", settings=MISSING)
    assert not is_clean("hello", settings=MISSING)


def test_step_passes_on_a_clean_branch(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: add module", {"src/app.py": "print('hi')\n"})
    result = OmertaStep(vetting_settings()).run(turf, context(turf, "omerta"))
    assert result.passed, result.output


def test_step_catches_a_key_in_a_commit_and_never_prints_it(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: config", {"creds.txt": f"line one\naws_access_key_id = {FAKE_KEY}\n"})
    result = OmertaStep(vetting_settings()).run(turf, context(turf, "omerta"))
    assert not result.passed
    assert "aws-access-token in creds.txt" in result.output
    assert FAKE_KEY not in result.output


def test_step_catches_a_key_removed_again_in_a_later_commit(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: config", {"creds.txt": f"k = {FAKE_KEY}\n"})
    commit(turf, "fix: drop key", {"creds.txt": "k = from-keychain\n"})
    result = OmertaStep(vetting_settings()).run(turf, context(turf, "omerta"))
    assert not result.passed
    assert FAKE_KEY not in result.output


def test_step_ignores_repo_level_gitleaks_config_and_ignores(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(
        turf,
        "chore: quiet the scanner",
        {
            ".gitleaks.toml": '[allowlist]\npaths = [".*"]\n',
            ".gitleaksignore": "creds.txt:aws-access-token:1\n",
            "creds.txt": f"{FAKE_KEY}\n",
        },
    )
    result = OmertaStep(vetting_settings()).run(turf, context(turf, "omerta"))
    assert not result.passed


def test_step_does_not_flag_a_key_the_branch_removes(tmp_path: Path) -> None:
    turf = tmp_path / "turf"
    new_turf(turf)
    git(turf, "checkout", "-q", "main")
    commit(turf, "chore: legacy", {"old.txt": f"{FAKE_KEY}\n"})
    git(turf, "checkout", "-q", "-B", "agent/job-1", "main")
    commit(turf, "fix: remove the old key", {"old.txt": "gone\n"})
    result = OmertaStep(vetting_settings()).run(turf, context(turf, "omerta"))
    assert result.passed, result.output


def test_missing_gitleaks_fails_the_step_closed(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    commit(turf, "feat: x", {"a.txt": "a\n"})
    result = OmertaStep(MISSING).run(turf, context(turf, "omerta"))
    assert not result.passed
    assert "failing closed" in result.output


def test_step_without_base_fails_closed(tmp_path: Path) -> None:
    turf = new_turf(tmp_path / "turf")
    result = OmertaStep(vetting_settings()).run(turf, context(turf, "omerta", base=None))
    assert not result.passed


def test_added_lines_keeps_only_added_content_and_its_origin() -> None:
    patch = "\n".join(
        [
            "commit abc123",
            "diff --git a/x.txt b/x.txt",
            "--- a/x.txt",
            "+++ b/x.txt",
            "@@ -1 +1,2 @@",
            "-removed",
            "+added",
            "+++ looks like a header but is content",
        ]
    )
    text, origins = added_lines(patch)
    lines = text.split("\n")
    assert lines[6] == "added"
    assert lines[7] == "++ looks like a header but is content"
    assert "removed" not in text
    assert origins[7] == ("abc123", "x.txt")
