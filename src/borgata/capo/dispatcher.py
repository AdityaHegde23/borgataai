"""Capo dispatcher: enqueue and run Capo hits, and record what happened (§8.3).

Two halves, so the engine can queue work and start it later in a separate process
(DECISIONS D-006):

- `enqueue_capo`: guards (racket blessed and active, not lying low, job open), crew
  clamped to the floor (§10) and to the Bank, hit row created `queued`, job checked out
  atomically. One short transaction with a ledger row.
- `run_hit`: for a hit already marked `running` (the engine or `send_capo` claims it):
  turf, hit folder outside the turf (contract, MCP config, read-only dossier snapshot,
  output), `claude -p` with the crew's explicit env, allow/deny lists, strict MCP config
  and a structured-result schema — never --dangerously-skip-permissions — with a
  wall-clock timeout and kill requests honoured. Result, tokens, real cost and session id
  go into `hits`; the job moves on; whisper `hit_finished`.

`send_capo` does both, synchronously, for Don's manual `borgata send capo`.
"""

from __future__ import annotations

import contextlib
import fnmatch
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from borgata import bank, gitident
from borgata.associates.mcp_config import generate, write_mcp_config
from borgata.associates.registry import AssociateError, load_associates
from borgata.capo import contract, crew_floor, escalation, turf
from borgata.config import Settings
from borgata.db import family, ledger, whispers
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.models import CrewName, Job, JobStatus, Racket
from borgata.plugins.protocols import Crew, Trade
from borgata.plugins.registry import Registry

ACTOR = "underboss"
OUTPUT = "output.jsonl"
BRIEF = "brief.md"  # the Consigliere's contract body, if it wrote one
ALLOWED = "allowed_paths.json"
RESUME = "resume_session"  # a Claude Code session id to continue on retry
_RESULT_TEXT_CAP = 4000
_INPUT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

KillReason = Literal["stall", "don", "lay_low", "lost"]
# kill reason → (hit status, job status, counts as an attempt)
_KILLS: dict[str, tuple[str, JobStatus, bool]] = {
    "stall": ("timeout", "failed", True),
    "don": ("killed", "failed", True),
    "lay_low": ("killed", "ready", False),
    "lost": ("killed", "ready", False),
}


class DispatchError(Exception):
    pass


@dataclass(frozen=True)
class Enqueued:
    hit_id: str
    crew: CrewName
    floor: CrewName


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


# ---------------------------------------------------------------------------- enqueue


def enqueue_capo(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    job_id: str,
    requested: CrewName,
    *,
    actor: str = "don",
) -> Enqueued:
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
        if family.lying_low(conn):
            raise DispatchError("the family is lying low; no new hits")
        trade = cast(Trade, registry.get("trades", racket.trade))
        floor_name, verdict = escalation.effective_floor(
            conn, racket, job, trade, settings.limits.capo_retries_local
        )
        if verdict == "exhausted":
            raise DispatchError(
                f"job {job.id!r} has used up its attempts (local and Claude); Don decides next"
            )
        minimum = cast(CrewName, floor_name)
        crew_name = crew_floor.clamp(requested, minimum)
        if crew_name == "claude" and minimum == "local" and not bank.state(conn).open:
            crew_name = "local"  # Bank closed: optional Claude work runs locally (D-004)
        crew = crew_for(settings, registry, crew_name)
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
        if verdict == "claude" and racket.priority != "P1" and not job.critical:
            ledger.write(
                conn,
                actor,
                "escalated",
                racket_id=racket.id,
                job_id=job.id,
                detail={"hit": hit_id, "reason": "local attempts used up"},
            )
    return Enqueued(hit_id, crew_name, minimum)


def crew_for(settings: Settings, registry: Registry, name: str) -> Crew:
    crew_settings = getattr(settings.crews, name, None)
    args = (crew_settings,) if crew_settings is not None else ()
    return cast(Crew, registry.get("crews", name, *args))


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
    """Enqueue and run one hit now, in this process (Don's manual trigger)."""
    queued = enqueue_capo(conn, settings, registry, job_id, requested, actor=actor)
    with transaction(conn):
        hits_repo.claim_start(conn, queued.hit_id)
    return run_hit(conn, settings, registry, queued.hit_id, env_source=env_source)


# ---------------------------------------------------------------------------- run


def run_hit(
    conn: sqlite3.Connection,
    settings: Settings,
    registry: Registry,
    hit_id: str,
    *,
    env_source: Mapping[str, str] | None = None,
) -> Outcome:
    hit = hits_repo.get(conn, hit_id)
    if hit is None or hit.job_id is None or hit.crew is None:
        raise DispatchError(f"no capo hit {hit_id!r}")
    job = jobs_repo.get(conn, hit.job_id)
    racket = rackets_repo.get(conn, hit.racket_id or "")
    assert job is not None and racket is not None
    crew = crew_for(settings, registry, hit.crew)
    hit_dir = hit_dir_for(settings, hit_id)
    hit_dir.mkdir(parents=True, exist_ok=True)

    t: turf.Turf | None = None
    try:
        if (reason := kill_requested(hit_dir)) is not None:
            return _finish(conn, settings, racket, job, crew, hit_id, None, *_killed(reason), {})
        identity = gitident.identity_env(racket)  # a bad identity fails the setup
        t = turf.create(racket, job, settings.turf_root)
        cmd, prompt = _prepare(settings, racket, job, crew, t, hit_dir)
    except Exception as exc:
        _finish(conn, settings, racket, job, crew, hit_id, t, "failed", f"setup: {exc}", {})
        raise DispatchError(f"could not set up the hit: {exc}") from exc

    env = {**crew.build_env(env_source), **identity}  # identity on top, never inherited
    status, reason, raw = _launch(conn, settings, racket, hit_id, cmd, prompt, t, env)
    _drop_snapshot(hit_dir)
    (hit_dir / "mcp.json").unlink(missing_ok=True)  # may hold resolved associate secrets
    return _finish(conn, settings, racket, job, crew, hit_id, t, status, reason, raw)


def finish_lost(
    conn: sqlite3.Connection, settings: Settings, registry: Registry, hit_id: str
) -> None:
    """Close a hit whose runner is gone (engine crash, reboot): job back to `ready`."""
    hit = hits_repo.get(conn, hit_id)
    if hit is None or hit.status != "running" or hit.job_id is None or hit.crew is None:
        return
    job = jobs_repo.get(conn, hit.job_id)
    racket = rackets_repo.get(conn, hit.racket_id or "")
    assert job is not None and racket is not None
    t = None
    if hit.turf_path and Path(hit.turf_path, ".git").exists():
        t = turf.for_job(racket, job, Path(hit.turf_path))
    raw = parse_stream(hit_dir_for(settings, hit_id) / OUTPUT)
    crew = crew_for(settings, registry, hit.crew)
    _drop_snapshot(hit_dir_for(settings, hit_id))
    _finish(conn, settings, racket, job, crew, hit_id, t, *_killed("lost"), raw)


def set_brief(
    settings: Settings,
    hit_id: str,
    contract: str,
    allowed_paths: list[str] | None = None,
    *,
    resume_session: str | None = None,
) -> None:
    """The Consigliere's contract body and allowed paths for a queued hit (§8.2.3).

    With `resume_session`, the Capo continues that Claude Code session (`--resume`) and the
    contract is the feedback for it (§8.3: retries keep their context).
    """
    hit_dir = hit_dir_for(settings, hit_id)
    hit_dir.mkdir(parents=True, exist_ok=True)
    (hit_dir / BRIEF).write_text(contract)
    (hit_dir / ALLOWED).write_text(json.dumps(allowed_paths or []))
    if resume_session:
        (hit_dir / RESUME).write_text(resume_session)


def allowed_paths_for(settings: Settings, hit_id: str) -> list[str]:
    path = hit_dir_for(settings, hit_id) / ALLOWED
    return list(json.loads(path.read_text())) if path.is_file() else []


def _interrupted_session(
    settings: Settings, job: Job, crew: Crew, t: turf.Turf, this_hit: str
) -> str:
    """The session of this job's previous hit if a pause (not a failure) cut it short, on
    the same crew and turf, so the Capo picks up where it was instead of starting cold."""
    from borgata.db.connection import connect

    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT id, crew, session_id, turf_path, status, exit_reason FROM hits "
            "WHERE job_id = ? AND role = 'capo' AND id != ? AND ended_at IS NOT NULL "
            "ORDER BY ended_at DESC LIMIT 1",
            (job.id, this_hit),
        ).fetchone()
    finally:
        conn.close()
    if row is None or row["status"] != "killed" or not row["session_id"]:
        return ""
    if row["exit_reason"] not in ("killed: lay_low", "killed: lost"):
        return ""
    if row["crew"] != crew.name or row["turf_path"] != str(t.path):
        return ""
    return str(row["session_id"])


def hit_dir_for(settings: Settings, hit_id: str) -> Path:
    return settings.hits_dir / hit_id


def request_kill(settings: Settings, hit_id: str, reason: KillReason, pid: int | None) -> None:
    """Ask a running hit to stop: the runner records `reason`, then its process group dies."""
    hit_dir = hit_dir_for(settings, hit_id)
    hit_dir.mkdir(parents=True, exist_ok=True)
    (hit_dir / "kill").write_text(reason)
    if pid:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def kill_requested(hit_dir: Path) -> str | None:
    path = hit_dir / "kill"
    return path.read_text().strip() if path.is_file() else None


def _killed(reason: str) -> tuple[str, str]:
    status = _KILLS.get(reason, _KILLS["don"])[0]
    return status, f"killed: {reason}"


def _prepare(
    settings: Settings, racket: Racket, job: Job, crew: Crew, t: turf.Turf, hit_dir: Path
) -> tuple[list[str], str]:
    snapshot = _snapshot_dossier(racket.dossier_path, hit_dir / "dossier")
    config = settings.home / "config" / "capo"
    brief = hit_dir / BRIEF
    allowed = allowed_paths_for(settings, hit_dir.name)
    extra = ("Only change files under: " + ", ".join(allowed)) if allowed else ""
    resume = (hit_dir / RESUME).read_text().strip() if (hit_dir / RESUME).is_file() else ""
    interrupted = "" if resume else _interrupted_session(settings, job, crew, t, hit_dir.name)
    if interrupted:  # a pause (`borgata stop`, lay low, reboot) cut the last hit short
        resume = interrupted
        prompt = (
            "You were interrupted: the machine was paused and this session has been resumed. "
            "Check what you already changed and committed on this branch, continue the job "
            "from there, commit, and give the structured result.\n\n"
            + (brief.read_text() if brief.is_file() else (job.description or job.title))
        )
    elif resume:  # the session already has the contract; send only the feedback
        prompt = brief.read_text() if brief.is_file() else "Continue the job."
    else:
        prompt = contract.render(
            config / "contract.md",
            racket,
            job,
            branch=t.branch,
            base=t.base,
            dossier=snapshot,
            description=brief.read_text() if brief.is_file() else None,
            extra=extra,
        )
    (hit_dir / "contract.md").write_text(prompt)
    mcp = hit_dir / "mcp.json"
    write_mcp_config(mcp, _mcp_servers(settings, racket))  # 0600; removed after the hit
    allow, deny = _tools(config / "tools.toml", racket)
    budget = _budget(settings, racket) if crew.name == "claude" else None
    cmd = [
        settings.claude_bin,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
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
        ",".join(_builtin_tools(allow, deny, local=crew.name == "local")),
        "--allowedTools",
        *allow,
        "--disallowedTools",
        *deny,
        *crew.claude_args(budget),
        *(["--resume", resume] if resume else []),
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
    env: dict[str, str],
) -> tuple[str, str, dict[str, Any]]:
    hit_dir = hit_dir_for(settings, hit_id)
    out_path, err_path = hit_dir / OUTPUT, hit_dir / "stderr.log"
    timeout_s = _wall_clock_min(settings, racket) * 60
    with out_path.open("w") as out, err_path.open("w") as err:
        # The prompt goes on stdin: variadic flags like --add-dir would swallow a positional.
        proc = subprocess.Popen(
            cmd,
            cwd=t.path,
            env=env,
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
            return "timeout", f"wall clock {timeout_s / 60:g} min exceeded", {}
    if (reason := kill_requested(hit_dir)) is not None:
        return (*_killed(reason), parse_stream(out_path))
    raw = parse_stream(out_path)
    if not raw.get("type"):
        return "failed", f"exit {proc.returncode}; no JSON result", raw
    if proc.returncode != 0 or raw.get("is_error") or raw.get("subtype") != "success":
        detail = raw.get("terminal_reason") or raw.get("subtype") or "error"
        return "failed", f"exit {proc.returncode}; {detail}", raw
    if not isinstance(raw.get("structured_output"), dict):
        # e.g. a local model that ran out of output tokens: "success" with no real result
        return "failed", "no structured result", raw
    return "succeeded", "completed", raw


def parse_stream(path: Path) -> dict[str, Any]:
    """The final `result` event of a stream-json run, plus the last rate-limit reading."""
    result: dict[str, Any] = {}
    rate: dict[str, Any] | None = None
    session: str | None = None  # from the init event, so even a killed hit can be resumed
    if not path.is_file():
        return result
    for line in path.read_text().splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event = cast(dict[str, Any], event)
        if event.get("type") == "system" and event.get("subtype") == "init":
            session = event.get("session_id") or session
        if event.get("type") == "result":
            result = event
        elif event.get("type") == "rate_limit_event":
            rate = event.get("rate_limit_info")
    if rate is not None:
        result["_rate_limit_info"] = rate
    if session and not result.get("session_id"):
        result["session_id"] = session
    return result


def _finish(
    conn: sqlite3.Connection,
    settings: Settings,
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
        # Only attempts at something the family denies count toward the P1 (D-044); a
        # command that simply isn't on the allow list is no alarm.
        "forbidden_denials": _forbidden_count(
            settings, racket, raw.get("permission_denials") or []
        ),
        "num_turns": raw.get("num_turns"),
        "duration_ms": raw.get("duration_ms"),
        "commits": commits,
    }
    job_status, counts = _job_after(status, reason)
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
        jobs_repo.record_attempt(conn, job.id, crew.name, branch, counts=counts)
        jobs_repo.set_status(conn, job.id, job_status)
        if status == "succeeded":
            rackets_repo.touch_progress(conn, racket.id)
        if crew.name == "claude":
            _feed_bank(conn, settings, raw)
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


def _job_after(status: str, reason: str) -> tuple[JobStatus, bool]:
    if status == "succeeded":
        return "vetting", True
    if reason.startswith("killed: "):
        _, job_status, counts = _KILLS.get(reason.removeprefix("killed: "), _KILLS["don"])
        return job_status, counts
    return "failed", True


def _feed_bank(conn: sqlite3.Connection, settings: Settings, raw: dict[str, Any]) -> None:
    info = raw.get("_rate_limit_info")
    if isinstance(info, dict):
        bank.observe(conn, cast(dict[str, Any], info), settings.engine)
    text = f"{raw.get('result') or ''} {raw.get('api_error_status') or ''}".lower()
    if raw.get("is_error") and ("usage limit" in text or "rate limit" in text or "429" in text):
        bank.limit_hit(conn, settings.engine, datetime.now(UTC))


def _snapshot_dossier(source: Path, dest: Path) -> Path:
    """A read-only copy of the dossier for this hit. The Capo can read it but can't change
    the real one, whatever its tools allow."""
    if dest.exists():
        _drop_snapshot(dest.parent)
    # Only the documents and the wiki: never index.db, agent memory or the manifest.
    for part in ("wiki", "raw"):
        if (source / part).is_dir():
            shutil.copytree(source / part, dest / part, ignore=shutil.ignore_patterns(".*"))
    (dest / "wiki").mkdir(parents=True, exist_ok=True)
    for path in [dest, *dest.rglob("*")]:
        mode = path.stat().st_mode
        path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return dest


def _mcp_servers(settings: Settings, racket: Racket) -> dict[str, Any]:
    """Exactly the racket's enabled associates (§3.6); with `--strict-mcp-config` nothing
    else is reachable. Secrets resolve from Keychain into this per-hit file only."""
    if not racket.associates:
        return {"mcpServers": {}}
    path = settings.associates.registry
    path = path if path.is_absolute() else settings.home / path
    try:
        return generate(
            list(racket.associates),
            load_associates(path),
            allow_egress=settings.associates.allow_egress,
        )
    except AssociateError as exc:
        raise DispatchError(f"associates: {exc}") from exc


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
        fam = tomllib.load(f)
    extra = racket.settings.get("capo_tools", {})
    deny = _unique([*fam.get("deny", []), *extra.get("deny", [])])
    allow = [a for a in _unique([*fam.get("allow", []), *extra.get("allow", [])]) if a not in deny]
    return allow, deny


def _forbidden_count(settings: Settings, racket: Racket, denials: list[Any]) -> int:
    """Denied tool calls that match the deny list (not merely missing from the allow list)."""
    try:
        _allow, deny = _tools(settings.home / "config" / "capo" / "tools.toml", racket)
    except OSError:
        return len(denials)
    patterns = [(d.split("(", 1)[0], d[d.index("(") + 1 : -1] if "(" in d else None) for d in deny]
    n = 0
    for d in denials:
        name = str((d or {}).get("tool_name") or "")
        command = str(((d or {}).get("tool_input") or {}).get("command") or "")
        for tool, pattern in patterns:
            if tool == name and (pattern is None or fnmatch.fnmatchcase(command, pattern)):
                n += 1
                break
    return n


def _builtin_tools(allow: list[str], deny: list[str], *, local: bool = False) -> list[str]:
    """The built-in tools the Capo is offered at all: those its allow list names, minus any
    the deny list bans outright.

    `--allowedTools` only grants permissions; without `--tools` every built-in tool's schema
    is still sent (about 19k tokens, mostly tools a Capo can't use). MCP tools come from the
    MCP config instead."""
    banned = {d.strip() for d in deny if "(" not in d}
    if local:  # a local subagent's different prompt would evict the agent lane's cache
        banned |= {"Task", "Agent"}
    names = (entry.split("(", 1)[0].strip() for entry in allow)
    return _unique([n for n in names if n and n not in banned and not n.startswith("mcp__")])


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _limit(settings: Settings, racket: Racket, key: str) -> Any:
    value = racket.settings.get("limits", {}).get(key)
    return value if value is not None else getattr(settings.limits, key)


def _wall_clock_min(settings: Settings, racket: Racket) -> float:
    return float(_limit(settings, racket, "capo_wall_clock_min"))


def _budget(settings: Settings, racket: Racket) -> float:
    return float(_limit(settings, racket, "claude_budget_usd_per_job"))


def _kill(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
