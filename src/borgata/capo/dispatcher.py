"""Capo dispatcher: send one Capo hit for one job and record what happened (§8.3).

Order of events, each state change in its own short transaction with a ledger row:

1. Guards: racket blessed and active, family not lying low, job open; crew clamped to the
   floor (§10). Hit row created, job checked out atomically.
2. Turf (git worktree on the job branch) and the hit folder, which holds everything that
   must not end up in the racket's commits: contract, MCP config, dossier snapshot, output.
3. `claude -p` with the crew's explicit environment, allow/deny lists, strict MCP config and
   a structured-result schema; never --dangerously-skip-permissions. Wall-clock timeout.
4. Result captured into `hits` (session id, tokens, real cost, structured result), job moved
   to `vetting` or `failed`, whisper `hit_finished`.

In Phase 1 this runs synchronously for Don's manual `borgata send capo`. The engine
(Phase 2) will call the same steps without blocking.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from borgata.capo import contract, crew_floor, turf
from borgata.config import Settings
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import ledger, whispers
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import Crew, Trade
from borgata.plugins.registry import Registry

ACTOR = "underboss"
_RESULT_TEXT_CAP = 4000


class DispatchError(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    hit_id: str
    job_id: str
    crew: CrewName
    status: str
    branch: str
    commits: int
    structured: dict[str, Any] | None
    cost_usd: float
    input_tokens: int | None
    output_tokens: int | None
    session_id: str | None
    exit_reason: str


def send_capo(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    job_id: str,
    requested: CrewName,
    *,
    actor: str = "don",
    env_source: Mapping[str, str] | None = None,
) -> Outcome:
    racket, job, crew, hit_id = _claim(conn, settings, registry, job_id, requested, actor)
    hit_dir = settings.hits_dir / hit_id
    try:
        t = turf.create(racket, job, settings.turf_root)
        cmd, prompt = _prepare(settings, racket, job, crew, t, hit_dir)
    except Exception as exc:
        _finish(conn, racket, job, crew, hit_id, None, "failed", f"setup: {exc}", {})
        raise DispatchError(f"could not set up the hit: {exc}") from exc

    status, reason, raw = _launch(conn, settings, racket, hit_id, cmd, prompt, t, crew, env_source)
    _drop_snapshot(hit_dir)
    return _finish(conn, racket, job, crew, hit_id, t, status, reason, raw)


def _claim(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    job_id: str,
    requested: CrewName,
    actor: str,
) -> tuple[Racket, Job, Crew, str]:
    with transaction(conn):
        job = jobs_repo.get(conn, job_id)
        if job is None:
            raise DispatchError(f"no job {job_id!r}")
        racket = rackets_repo.get(conn, job.racket_id)
        assert racket is not None  # foreign key
        if not racket.blessed:
            raise DispatchError(f"racket {racket.id!r} is not blessed")
        if racket.status != "active":
            raise DispatchError(f"racket {racket.id!r} is {racket.status}")
        if _lying_low(conn):
            raise DispatchError("the family is lying low; no new hits")
        trade = cast(Trade, registry.get("trades", racket.trade))
        minimum = crew_floor.floor(racket, job, trade)
        crew_name = crew_floor.clamp(requested, minimum)
        crew_settings = getattr(settings.crews, crew_name, None)
        args = (crew_settings,) if crew_settings is not None else ()
        crew = cast(Crew, registry.get("crews", crew_name, *args))
        hit_id = hits_repo.create(
            conn, role="capo", model=crew.model, racket_id=racket.id, job_id=job.id, crew=crew_name
        )
        if not jobs_repo.checkout(conn, job.id, hit_id):
            raise DispatchError(f"job {job.id!r} is {job.status}, not open for a hit")
        ledger.write(
            conn,
            actor,
            "capo_sent",
            racket_id=racket.id,
            job_id=job.id,
            detail={"hit": hit_id, "requested": requested, "floor": minimum, "crew": crew_name},
        )
    return racket, job, crew, hit_id


def _prepare(
    settings: Settings, racket: Racket, job: Job, crew: Crew, t: turf.Turf, hit_dir: Path
) -> tuple[list[str], str]:
    hit_dir.mkdir(parents=True, exist_ok=False)
    snapshot = _snapshot_dossier(racket.dossier_path, hit_dir / "dossier")
    config = settings.home / "config" / "capo"
    prompt = contract.render(
        config / "contract.md", racket, job, branch=t.branch, base=t.base, dossier=snapshot
    )
    (hit_dir / "contract.md").write_text(prompt)
    mcp = hit_dir / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {}}))  # associates arrive in Phase 7
    allow, deny = _tools(config / "tools.toml", racket)
    budget = _budget(settings, racket) if crew.name == "claude" else None
    cmd = [
        settings.claude_bin,
        "-p",
        "--output-format",
        "json",
        "--permission-mode",
        "acceptEdits",
        "--setting-sources",
        "project",
        "--strict-mcp-config",
        "--mcp-config",
        str(mcp),
        "--add-dir",
        str(snapshot),
        "--append-system-prompt",
        (config / "system.md").read_text(),
        "--json-schema",
        json.dumps(contract.RESULT_SCHEMA),
        "--tools",
        ",".join(_builtin_tools(allow, deny)),
        "--allowedTools",
        *allow,
        "--disallowedTools",
        *deny,
        *crew.claude_args(budget),
    ]
    assert "--dangerously-skip-permissions" not in cmd
    return cmd, prompt


def _launch(
    conn: sqlite3.Connection,
    settings: Settings,
    racket: Racket,
    hit_id: str,
    cmd: list[str],
    prompt: str,
    t: turf.Turf,
    crew: Crew,
    env_source: Mapping[str, str] | None,
) -> tuple[str, str, dict[str, Any]]:
    hit_dir = settings.hits_dir / hit_id
    out_path, err_path = hit_dir / "output.json", hit_dir / "stderr.log"
    timeout_s = _wall_clock_min(settings, racket) * 60
    with out_path.open("w") as out, err_path.open("w") as err:
        # The prompt goes on stdin: variadic flags like --add-dir would swallow a positional.
        proc = subprocess.Popen(
            cmd,
            cwd=t.path,
            env=crew.build_env(env_source),
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=err,
            text=True,
            start_new_session=True,
        )
        with transaction(conn):
            hits_repo.set_running(conn, hit_id, pid=proc.pid, turf_path=t.path, log_path=out_path)
        try:
            proc.communicate(prompt, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill(proc)
            return "timeout", f"wall clock {timeout_s // 60} min exceeded", {}
    try:
        raw = json.loads(out_path.read_text() or "null")
    except json.JSONDecodeError:
        raw = None
    if not isinstance(raw, dict):
        return "failed", f"exit {proc.returncode}; no JSON result", {}
    raw = cast(dict[str, Any], raw)
    if proc.returncode != 0 or raw.get("is_error") or raw.get("subtype") != "success":
        detail = raw.get("terminal_reason") or raw.get("subtype") or "error"
        return "failed", f"exit {proc.returncode}; {detail}", raw
    if not isinstance(raw.get("structured_output"), dict):
        # e.g. a local model that ran out of output tokens: "success" with no real result
        return "failed", "no structured result", raw
    return "succeeded", "completed", raw


def _finish(
    conn: sqlite3.Connection,
    racket: Racket,
    job: Job,
    crew: Crew,
    hit_id: str,
    t: turf.Turf | None,
    status: str,
    reason: str,
    raw: dict[str, Any],
) -> Outcome:
    usage = raw.get("usage") or {}
    input_tokens = sum(int(usage.get(k) or 0) for k in _INPUT_KEYS) if usage else None
    output_tokens = int(usage["output_tokens"]) if "output_tokens" in usage else None
    structured = raw.get("structured_output")
    structured = structured if isinstance(structured, dict) else None
    cost = crew.cost_usd(raw) if raw else 0.0
    branch = t.branch if t else turf.branch_for(racket, job)
    commits = turf.commits_ahead(t) if t else 0
    result = {
        "structured": structured,
        "text": str(raw.get("result") or "")[:_RESULT_TEXT_CAP],
        "permission_denials": raw.get("permission_denials") or [],
        "num_turns": raw.get("num_turns"),
        "duration_ms": raw.get("duration_ms"),
        "commits": commits,
    }
    job_status = "vetting" if status == "succeeded" else "failed"
    with transaction(conn):
        hits_repo.finish(
            conn,
            hit_id,
            status=cast(Any, status),
            exit_reason=reason,
            session_id=raw.get("session_id"),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            result=result,
        )
        jobs_repo.record_attempt(conn, job.id, crew.name, branch)
        jobs_repo.set_status(conn, job.id, job_status)
        ledger.write(
            conn,
            ACTOR,
            "capo_finished",
            racket_id=racket.id,
            job_id=job.id,
            detail={"hit": hit_id, "status": status, "reason": reason, "job_status": job_status},
        )
        whispers.add(
            conn, "hit_finished", racket_id=racket.id, job_id=job.id, payload={"hit": hit_id}
        )
    return Outcome(
        hit_id=hit_id,
        job_id=job.id,
        crew=crew.name,
        status=status,
        branch=branch,
        commits=commits,
        structured=structured,
        cost_usd=cost,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        session_id=raw.get("session_id"),
        exit_reason=reason,
    )


_INPUT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _snapshot_dossier(source: Path, dest: Path) -> Path:
    """A read-only copy of the dossier for this hit. The Capo can read it but can't change
    the real one, whatever its tools allow."""
    if source.is_dir():
        shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".*"))
    else:
        (dest / "wiki").mkdir(parents=True)
    for path in [dest, *dest.rglob("*")]:
        mode = path.stat().st_mode
        path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return dest


def _drop_snapshot(hit_dir: Path) -> None:
    snapshot = hit_dir / "dossier"
    if not snapshot.exists():
        return
    for path in [snapshot, *snapshot.rglob("*")]:
        path.chmod(path.stat().st_mode | stat.S_IWUSR)
    shutil.rmtree(snapshot)


def _tools(tools_toml: Path, racket: Racket) -> tuple[list[str], list[str]]:
    """Family defaults plus the racket's additions. A racket can add denials, never lift one."""
    with tools_toml.open("rb") as f:
        family = tomllib.load(f)
    extra = racket.settings.get("capo_tools", {})
    deny = _unique([*family.get("deny", []), *extra.get("deny", [])])
    allow = [
        a for a in _unique([*family.get("allow", []), *extra.get("allow", [])]) if a not in deny
    ]
    return allow, deny


def _builtin_tools(allow: list[str], deny: list[str]) -> list[str]:
    """The built-in tools the Capo is offered at all: those its allow list names, minus any
    the deny list bans outright.

    `--allowedTools` only grants permissions; without `--tools` every built-in tool's schema
    is still sent (about 19k tokens, mostly tools a Capo can't use). MCP tools come from the
    MCP config instead."""
    banned = {d.strip() for d in deny if "(" not in d}
    names = (entry.split("(", 1)[0].strip() for entry in allow)
    return _unique([n for n in names if n and n not in banned and not n.startswith("mcp__")])


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _limit(settings: Settings, racket: Racket, key: str) -> Any:
    value = racket.settings.get("limits", {}).get(key)
    return value if value is not None else getattr(settings.limits, key)


def _wall_clock_min(settings: Settings, racket: Racket) -> int:
    return int(_limit(settings, racket, "capo_wall_clock_min"))


def _budget(settings: Settings, racket: Racket) -> float:
    return float(_limit(settings, racket, "claude_budget_usd_per_job"))


def _lying_low(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM family WHERE key = 'lying_low'").fetchone()
    return bool(row) and row["value"] in ("1", "true")


def _kill(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
