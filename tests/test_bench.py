"""Phase 8 acceptance: one command produces a comparison report."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from borgata.bench.run import run_all
from borgata.bench.score import jaccard
from borgata.config import Settings
from tests.conftest import FAKE_CLAUDE, MIGRATIONS, REPO_ROOT
from tests.fakes import Script, call


def _history(repo: Path) -> tuple[str, str]:
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git = ["git", "-C", str(repo), "-c", "user.name=don", "-c", "user.email=don@example.com"]

    def commit(path: str, text: str, msg: str) -> str:
        (repo / path).write_text(text)
        subprocess.run([*git, "add", path], check=True)
        subprocess.run([*git, "commit", "-q", "-m", msg], check=True)
        return subprocess.run(
            [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()

    before = commit("README.md", "demo\n", "init")
    change = commit("capo_output.txt", "work\n", "feat: add capo output")
    return before, change


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Settings]:
    home = tmp_path / "home"
    (home / ".fake-claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    repo = tmp_path / "racket"
    before, change = _history(repo)
    cases = tmp_path / "cases.yaml"
    cases.write_text(
        yaml.safe_dump(
            {
                "repo": str(repo),
                "configurations": ["plain_local", "borgata_fallback", "borgata_local"],
                "max_ticks": 4,
                "cases": [
                    {
                        "id": "capo-output",
                        "kind": "feature",
                        "before": before,
                        "change": change,
                        "title": "Add capo output",
                        "description": "write capo_output.txt",
                    }
                ],
            }
        )
    )
    settings = Settings(home=REPO_ROOT, migrations_dir=MIGRATIONS, claude_bin=str(FAKE_CLAUDE))
    settings.old_jobs.semantic = False
    return cases, settings


def test_one_command_produces_a_comparison_report(
    setup: tuple[Path, Settings], tmp_path: Path
) -> None:
    cases, settings = setup

    def scripted(_ctx: object) -> Script:
        # The "agent" config: a scripted Consigliere sends the Capo, then opens the PR.
        from borgata.db.connection import connect

        job = (
            connect(Path(tmp_path / "work" / "capo-output--borgata_local" / "data" / "borgata.db"))
            .execute("SELECT id FROM jobs")
            .fetchone()["id"]
        )
        return Script(
            call("send_capo", job_id=job, contract="write capo_output.txt"),
            call("open_pr", job_id=job, title="Add capo output", body="done"),
            call("end_tick", summary="done"),
        )

    scores, report = run_all(
        cases,
        settings,
        out_dir=tmp_path / "reports",
        workdir=tmp_path / "work",
        model_factory=scripted,
    )
    by_config = {s.config: s for s in scores}
    assert set(by_config) == {"plain_local", "borgata_fallback", "borgata_local"}
    plain = by_config["plain_local"]
    assert plain.outcome == "vetted" and plain.vetting_passed and plain.hits == 1
    assert plain.files_touched == ["capo_output.txt"] and plain.convention_match == 1.0
    for name in ("borgata_fallback", "borgata_local"):
        s = by_config[name]
        assert s.outcome == "pr", (name, s.note)
        assert s.vetting_passed and s.convention_match == 1.0
    text = report.read_text()
    assert report.parent == tmp_path / "reports" and report.suffix == ".md"
    assert "## capo-output" in text and "## Totals" in text
    assert "| plain_local | vetted | pass | 100%" in text
    # Replays never touch the source repo or any remote.
    work = tmp_path / "work" / "capo-output--plain_local" / "racket"
    assert (
        subprocess.run(
            ["git", "-C", str(work), "remote"], capture_output=True, text=True
        ).stdout.strip()
        == ""
    )


def test_a_broken_run_is_reported_not_raised(setup: tuple[Path, Settings], tmp_path: Path) -> None:
    cases, settings = setup
    data = yaml.safe_load(cases.read_text())
    data["cases"][0]["before"] = "0" * 40  # no such commit
    data["configurations"] = ["plain_local"]
    cases.write_text(yaml.safe_dump(data))
    scores, report = run_all(cases, settings, out_dir=tmp_path / "r", workdir=tmp_path / "w")
    assert scores[0].outcome == "error" and "error" in report.read_text()


def test_jaccard() -> None:
    assert jaccard(["a", "b"], ["b", "c"]) == pytest.approx(1 / 3)
    assert jaccard([], []) is None
    assert jaccard(["a"], []) == 0.0
