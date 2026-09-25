"""Integration tests for the Capo dispatcher with a fake `claude` and a throwaway repo."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from borgata.capo import dispatcher
from borgata.capo.dispatcher import DispatchError, send_capo
from borgata.config import Settings
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.models import Job
from borgata.plugins.registry import get_registry
from borgata.recruiter import enlist, survey
from tests.conftest import MIGRATIONS, REPO_ROOT, MakeRepo

FAKE = Path(__file__).parent / "fixtures" / "fake_claude.py"


@dataclass
class Family:
    db: sqlite3.Connection
    settings: Settings
    repo: Path
    home: Path

    def job(self, **kw: Any) -> Job:
        return jobs_repo.create(self.db, "demo", "Add capo output", **kw)

    def mode(self, mode: str) -> None:
        (self.home / ".fake-claude" / "mode").write_text(mode)

    def calls(self) -> list[dict[str, Any]]:
        path = self.home / ".fake-claude" / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def send(self, job: Job, crew: str = "local") -> dispatcher.Outcome:
        return send_capo(self.db, self.settings, get_registry(), job.id, crew)  # type: ignore[arg-type]


@pytest.fixture
def family(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch
) -> Family:
    home = tmp_path / "home"
    (home / ".fake-claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    # Secrets in Borgata's own environment must never reach a hit.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-leak")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://leak")
    monkeypatch.setenv("GH_TOKEN", "ghp_leak")
    settings = Settings(
        home=REPO_ROOT,
        data_dir=tmp_path / "data",
        dossiers_root=tmp_path / "dossiers",
        turf_root=tmp_path / "turf",
        migrations_dir=MIGRATIONS,
        claude_bin=str(FAKE),
    )
    repo = make_repo()
    (repo / "README.md").write_text("demo\n")
    git = ["git", "-C", str(repo), "-c", "user.name=don", "-c", "user.email=don@example.com"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    racket = enlist(db, survey(repo), get_registry(), settings.dossiers_root)
    (racket.dossier_path / "wiki" / "context.md").write_text("business context\n")
    rackets_repo.set_blessed(db, "demo", True)
    return Family(db, settings, repo, home)


def _head(repo: Path, ref: str = "HEAD") -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", ref], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_local_hit_is_recorded_end_to_end(family: Family) -> None:
    base = _head(family.repo)
    job = family.job(description="write capo_output.txt")
    out = family.send(job)

    assert out.status == "succeeded" and out.crew == "local"
    assert out.commits == 1 and out.branch == f"agent/{job.id}"
    hit = hits_repo.get(family.db, out.hit_id)
    assert hit is not None
    assert (hit.status, hit.role, hit.crew, hit.model) == (
        "succeeded",
        "capo",
        "local",
        "qwen3.8:27b",
    )
    assert hit.session_id == "sess-123"
    assert (hit.input_tokens, hit.output_tokens) == (1110, 50)
    assert hit.cost_usd == 0.0  # local tokens are free, whatever Claude Code estimates
    assert hit.result is not None
    assert hit.result["structured"]["learnings"] == ["tests live in tests/"]

    after = jobs_repo.get(family.db, job.id)
    assert after is not None
    assert (after.status, after.attempts, after.crew_used) == ("vetting", 1, "local")
    actions = [r["action"] for r in family.db.execute("SELECT action FROM ledger")]
    assert "capo_sent" in actions and "capo_finished" in actions
    assert family.db.execute("SELECT type FROM whispers WHERE type='hit_finished'").fetchone()

    # Turf is isolated: the racket's own checkout and base branch are untouched.
    assert _head(family.repo) == base
    assert not (family.repo / "capo_output.txt").exists()
    [call] = family.calls()
    turf = Path(call["cwd"])
    assert turf.is_relative_to(family.settings.turf_root)
    assert (turf / "capo_output.txt").exists()
    # Hit files live outside the turf, so they can't end up in the racket's commits.
    assert not (turf / ".borgata").exists()
    hit_dir = family.settings.hits_dir / out.hit_id
    assert (hit_dir / "contract.md").read_text() == call["stdin"]
    assert not (hit_dir / "dossier").exists()  # snapshot removed after the hit


def test_launch_flags_are_locked_down(family: Family) -> None:
    family.send(family.job())
    [call] = family.calls()
    argv = call["argv"]
    assert "--dangerously-skip-permissions" not in argv
    assert argv[:1] == ["-p"]
    for flag in ("--strict-mcp-config", "--json-schema", "--append-system-prompt"):
        assert flag in argv
    assert argv[argv.index("--setting-sources") + 1] == "project"
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    deny = argv[argv.index("--disallowedTools") + 1 :]
    assert "Bash(git push*)" in deny and "WebFetch" in deny
    assert "Contract: Add capo output" in call["stdin"]
    # Only the allowed built-in tools are offered at all (#35); denied ones never are.
    tools = argv[argv.index("--tools") + 1].split(",")
    assert tools == ["Read", "Edit", "Write", "Glob", "Grep", "TodoWrite", "Task", "Bash"]


def test_builtin_tools_follow_allow_and_deny() -> None:
    allow = ["Read", "Bash(git status*)", "Bash(ls*)", "WebFetch", "mcp__db__query", "Edit"]
    deny = ["WebFetch", "Bash(git push*)"]
    assert dispatcher._builtin_tools(allow, deny) == ["Read", "Bash", "Edit"]


def test_dossier_is_read_only_to_the_capo(family: Family) -> None:
    family.send(family.job())
    [call] = family.calls()
    assert call["add_dir_writes"] == ["refused"]
    wiki = family.settings.dossiers_root / "demo" / "wiki"
    assert not (wiki / "capo-was-here.md").exists()
    assert (wiki / "context.md").read_text() == "business context\n"


def test_no_local_crew_or_secret_variables_leak(family: Family) -> None:
    family.send(family.job(), "local")
    family.send(family.job(), "claude")
    local, claude = (c["env"] for c in family.calls())
    for env in (local, claude):
        assert "GH_TOKEN" not in env
        assert env["HOME"] == str(family.home)
    assert local["ANTHROPIC_BASE_URL"] == "http://localhost:11434"
    assert local["ANTHROPIC_API_KEY"] == ""
    assert not [k for k in claude if k.startswith("ANTHROPIC_")]
    # Local hits keep the prompt prefix stable for Ollama's cache (#35); Claude hits don't.
    assert local["CLAUDE_CODE_MODEL_CAPABILITIES"] == "-mid_conv_system"
    assert local["CLAUDE_CODE_TOTAL_TOKENS_REMINDER"] == "off"
    assert not [k for k in claude if k.startswith("CLAUDE_")]


def test_claude_hit_records_real_cost_and_budget(family: Family) -> None:
    out = family.send(family.job(), "claude")
    hit = hits_repo.get(family.db, out.hit_id)
    assert hit is not None and hit.crew == "claude" and hit.model == "opus"
    assert hit.cost_usd == 1.23
    argv = family.calls()[0]["argv"]
    assert argv[argv.index("--max-budget-usd") + 1] == "5.00"


def test_crew_floor_raises_a_critical_job_to_claude(family: Family) -> None:
    out = family.send(family.job(critical=True), "local")
    assert out.crew == "claude"
    row = family.db.execute("SELECT detail FROM ledger WHERE action = 'capo_sent'").fetchone()
    assert json.loads(row["detail"])["floor"] == "claude"


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("error", "error_during_execution"),
        ("garbage", "no JSON result"),
        ("api_error", "api_error"),
        ("no_structured", "no structured result"),
    ],
)
def test_failed_hits_fail_the_job(family: Family, mode: str, reason: str) -> None:
    family.mode(mode)
    job = family.job()
    out = family.send(job)
    assert out.status == "failed" and reason in out.exit_reason
    after = jobs_repo.get(family.db, job.id)
    assert after is not None and after.status == "failed" and after.attempts == 1


def test_wall_clock_timeout_kills_the_hit(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dispatcher, "_wall_clock_min", lambda s, r: 0.02)
    family.mode("sleep")
    out = family.send(family.job())
    assert out.status == "timeout"
    hit = hits_repo.get(family.db, out.hit_id)
    assert hit is not None and hit.status == "timeout" and hit.ended_at


def test_guards_refuse_without_creating_a_hit(family: Family) -> None:
    job = family.job()
    rackets_repo.set_blessed(family.db, "demo", False)
    with pytest.raises(DispatchError, match="not blessed"):
        family.send(job)
    rackets_repo.set_blessed(family.db, "demo", True)
    family.db.execute("INSERT INTO family (key, value) VALUES ('lying_low', '1')")
    with pytest.raises(DispatchError, match="lying low"):
        family.send(job)
    family.db.execute("DELETE FROM family WHERE key = 'lying_low'")
    jobs_repo.set_status(family.db, job.id, "in_review")
    with pytest.raises(DispatchError, match="not open"):
        family.send(job)
    with pytest.raises(DispatchError, match="no job"):
        send_capo(family.db, family.settings, get_registry(), "j-nope", "local")
    assert family.db.execute("SELECT COUNT(*) FROM hits").fetchone()[0] == 0
    assert not (family.home / ".fake-claude" / "calls.jsonl").exists()


def test_turf_root_inside_a_repo_is_refused(family: Family) -> None:
    family.settings.turf_root = family.repo / "turf"
    job = family.job()
    with pytest.raises(DispatchError, match="inside the git repo"):
        family.send(job)
    after = jobs_repo.get(family.db, job.id)
    assert after is not None and after.status == "failed"
