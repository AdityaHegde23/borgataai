"""Phase 1 acceptance on real models: the same small job on both crews.

Run explicitly (calls Ollama and Anthropic; the Claude hit is capped at $1):
    uv run pytest -m live tests/test_live_capo.py -s
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest

from borgata.capo.dispatcher import send_capo
from borgata.config import FamilyLimits, Settings
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.plugins.registry import get_registry
from borgata.recruiter import enlist, survey
from tests.conftest import MIGRATIONS, REPO_ROOT, MakeRepo

pytestmark = pytest.mark.live

JOB = (
    "Fix the bug in calc.py",
    "`add(a, b)` returns the difference instead of the sum. Fix it and commit.",
)


@pytest.mark.parametrize("crew", ["local", "claude"])
def test_same_small_job_on_both_crews(
    crew: str, db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo
) -> None:
    settings = Settings(
        home=REPO_ROOT,
        data_dir=tmp_path / "data",
        dossiers_root=tmp_path / "dossiers",
        turf_root=Path.home() / ".borgata" / "turf-live-test",
        migrations_dir=MIGRATIONS,
        limits=FamilyLimits(capo_wall_clock_min=15, claude_budget_usd_per_job=1.0),
    )
    repo = make_repo(f"calc-{crew}")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git = ["git", "-C", str(repo), "-c", "user.name=don", "-c", "user.email=don@example.com"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    enlist(db, survey(repo), get_registry(), settings.dossiers_root)
    rackets_repo.set_blessed(db, f"calc-{crew}", True)
    job = jobs_repo.create(db, f"calc-{crew}", JOB[0], description=JOB[1])

    out = send_capo(db, settings, get_registry(), job.id, crew)  # type: ignore[arg-type]
    print(f"\n{crew}: {out}")

    hit = hits_repo.get(db, out.hit_id)
    assert hit is not None
    assert hit.status == "succeeded", hit.exit_reason
    assert hit.session_id and hit.input_tokens and hit.output_tokens
    assert hit.result and hit.result["structured"], "no structured result"
    assert out.commits >= 1
    turf = Path(hit.turf_path or "")
    assert "a + b" in (turf / "calc.py").read_text()
    assert "a - b" in (repo / "calc.py").read_text()  # the racket's checkout is untouched
    if crew == "claude":
        assert hit.cost_usd is not None and 0 < hit.cost_usd <= 1.5
    else:
        assert hit.cost_usd == 0.0
    subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(turf)])
