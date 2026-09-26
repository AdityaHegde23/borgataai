"""Replay one case under one configuration on a throwaway clone (§18 step 3).

Every run gets its own Borgata instance (database, dossiers, turf) under
`~/.borgata/bench/<run>/`, a clone of the racket at the case's `before` commit with no
remote (nothing can be pushed), and the `bench` front, which only records PRs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import structlog

from borgata.bench.cases import Case, CasesFile, ConfigName
from borgata.bench.front import PRS_FILE_ENV
from borgata.bench.score import RunScore, changed_files, jaccard, reference_files
from borgata.capo.dispatcher import DispatchError, run_hit, send_capo
from borgata.config import EngineSettings, OldJobsSettings, Settings
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db.connection import connect
from borgata.db.migrate import migrate
from borgata.db.tx import transaction
from borgata.plugins.registry import BUILTINS, Registry
from borgata.recruiter import Draft, enlist

log = structlog.get_logger(__name__)
ModelFactory = Callable[[Any], Any]  # tick context -> tool-bound model (tests pass scripts)
DONE_STATES = ("in_review", "blocked", "done", "cancelled")


def bench_registry() -> Registry:
    builtins = {k: dict(v) for k, v in BUILTINS.items()}
    builtins["fronts"] = {"bench": "borgata.bench.front:BenchFront"}
    return Registry(builtins=builtins)  # type: ignore[arg-type]


def run_case(
    spec: CasesFile,
    case: Case,
    config: ConfigName,
    *,
    base_settings: Settings,
    workdir: Path,
    model_factory: ModelFactory | None = None,
) -> RunScore:
    score = RunScore(case=case.id, config=config)
    score.reference_files = reference_files(spec.repo, case.before, case.change)
    run_dir = workdir / f"{case.id}--{config}"
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True)
    started = time.monotonic()
    try:
        repo = _clone(spec.repo, case.before, spec.base_branch, run_dir / "racket")
        settings = _settings(base_settings, run_dir, config)
        os.environ[PRS_FILE_ENV] = str(run_dir / "prs.jsonl")
        conn = connect(settings.db_path)
        migrate(conn, settings.migrations_dir)
        registry = bench_registry()
        racket_id = _enlist(conn, settings, registry, spec, repo, config)
        job = jobs_repo.create(conn, racket_id, case.title, description=case.description)
        if config.startswith("plain"):
            _plain(
                conn, settings, registry, job.id, "claude" if config == "plain_claude" else "local"
            )
        else:
            _borgata(conn, settings, registry, spec, job.id, config, model_factory)
        _collect(conn, score, job.id, case, settings)
        conn.close()
    except Exception as exc:  # one broken run must not stop the benchmark
        log.exception("bench_run_failed", case=case.id, config=config)
        score.outcome, score.note = "error", str(exc)[:200]
    finally:
        os.environ.pop(PRS_FILE_ENV, None)
    score.wall_s = round(time.monotonic() - started, 1)
    score.convention_match = jaccard(score.files_touched, score.reference_files)
    return score


def _clone(source: Path, before: str, base_branch: str, dest: Path) -> Path:
    def git(*args: str, cwd: Path | None = None) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=300)

    git("clone", "--quiet", "--no-hardlinks", str(source), str(dest))
    git("checkout", "--quiet", "-B", base_branch, before, cwd=dest)
    git("remote", "remove", "origin", cwd=dest)  # a replay can never push
    return dest


def _settings(base: Settings, run_dir: Path, config: ConfigName) -> Settings:
    turf = Path.home() / ".borgata" / "bench-turf" / run_dir.parent.name / run_dir.name
    shutil.rmtree(turf, ignore_errors=True)
    return base.model_copy(
        update={
            "data_dir": run_dir / "data",
            "dossiers_root": run_dir / "dossiers",
            "turf_root": turf,
            "engine": EngineSettings(direct_dispatch=False, underboss_agent=False),
            "old_jobs": OldJobsSettings(
                **{
                    **base.old_jobs.model_dump(),
                    "semantic": base.old_jobs.semantic and config != "borgata_fallback",
                }
            ),
        }
    )


def _enlist(
    conn: Any,
    settings: Settings,
    registry: Registry,
    spec: CasesFile,
    repo: Path,
    config: ConfigName,
) -> str:
    fields: dict[str, Any] = {
        "id": "bench",
        "name": f"bench ({config})",
        "trade": spec.trade,
        "front": "bench",
        "git": {"base_branch": spec.base_branch},
        "vetting": [v.model_dump() for v in spec.vetting],
        "crew": "claude" if config == "borgata_claude" else "local",
    }
    racket = enlist(conn, Draft(repo.resolve(), fields), registry, settings.dossiers_root)
    rackets_repo.set_blessed(conn, racket.id, True)
    return racket.id


def _plain(conn: Any, settings: Settings, registry: Registry, job_id: str, crew: str) -> None:
    """Claude Code headless with Borgata's launch flags, no Consigliere; then vetting."""
    out = send_capo(conn, settings, registry, job_id, crew)  # type: ignore[arg-type]
    from borgata.agentshell import Budget
    from borgata.consigliere.context import TickContext
    from borgata.consigliere.review import review_hit

    racket = rackets_repo.get(conn, "bench")
    assert racket is not None
    review_hit(
        TickContext(conn, settings, registry, racket, out.hit_id, Budget(1, 1, 1)), out.hit_id
    )


def _borgata(
    conn: Any,
    settings: Settings,
    registry: Registry,
    spec: CasesFile,
    job_id: str,
    config: ConfigName,
    model_factory: ModelFactory | None,
) -> None:
    """The Consigliere drives: ticks, Capo hits in between, until the job settles."""
    from borgata.consigliere.runner import run_tick

    fallback = config == "borgata_fallback"
    for _ in range(spec.max_ticks):
        with transaction(conn):
            tick = hits_repo.create(
                conn,
                role="consigliere",
                model="bench",
                racket_id="bench",
                job_id=None,
                crew="local",
            )
            hits_repo.claim_start(conn, tick)
        model = None
        if not fallback and model_factory is not None:
            model = model_factory(None)
        run_tick(conn, settings, registry, tick, model=model, fallback=fallback)
        queued = [h for h in hits_repo.with_status(conn, "queued") if h.role == "capo"]
        for hit in queued:
            hits_repo.claim_start(conn, hit.id)
            try:
                run_hit(conn, settings, registry, hit.id)
            except DispatchError as exc:
                log.warning("bench_hit_failed", hit=hit.id, error=str(exc)[:200])
        job = jobs_repo.get(conn, job_id)
        if job is None or (job.status in DONE_STATES and not queued):
            return


def _collect(conn: Any, score: RunScore, job_id: str, case: Case, settings: Settings) -> None:
    job = jobs_repo.get(conn, job_id)
    assert job is not None
    rows = conn.execute(
        "SELECT * FROM hits WHERE job_id = ? AND role = 'capo' ORDER BY rowid", (job_id,)
    ).fetchall()
    score.hits = len(rows)
    for r in rows:
        score.input_tokens += r["input_tokens"] or 0
        score.output_tokens += r["output_tokens"] or 0
        if r["crew"] == "claude":
            score.claude_usd += r["cost_usd"] or 0.0
    score.claude_usd = round(score.claude_usd, 4)
    last_turf = next((r["turf_path"] for r in reversed(rows) if r["turf_path"]), None)
    if last_turf and Path(last_turf, ".git").exists():
        score.files_touched = changed_files(Path(last_turf), f"{case.before}..HEAD")
    import json

    vetting = None
    for r in reversed(rows):
        vetting = (json.loads(r["result"]) if r["result"] else {}).get("vetting")
        if vetting:
            break
    score.vetting_passed = bool(vetting and vetting.get("passed"))
    score.interventions = conn.execute(
        "SELECT COUNT(*) FROM sitdowns WHERE job_id = ?", (job_id,)
    ).fetchone()[0]
    score.escalations = conn.execute(
        "SELECT COUNT(*) FROM ledger WHERE action = 'escalated' AND job_id = ?", (job_id,)
    ).fetchone()[0]
    score.outcome = {"in_review": "pr", "blocked": "blocked", "done": "pr"}.get(
        job.status, "vetted" if score.vetting_passed else "failed"
    )
