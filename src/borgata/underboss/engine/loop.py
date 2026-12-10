"""The Underboss engine loop (§3.2, §9). Deterministic; NO LLM imports (a test enforces it).

Each tick:
1. heartbeat (for the Lookout)
2. reconcile: `running` hits whose runner is gone are closed as lost, jobs requeued
3. whispers: kill requests, lay low; other events mark the racket's Consigliere for a wake
4. stall detection: kill hits with no output and no turf change for `stall_min`
5. the Bank: reopen after its reset time
6. racket rules: starvation boost, stale-racket kick-up
7. dispatch (unless lying low): direct dispatch of ready jobs (D-007), then start queued
   hits within the lanes, re-routing crews per the Bank and priority rules (D-002..D-004)

Hits run in separate runner processes (D-006), so a tick never blocks on a model.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import structlog

from borgata import bank, importer
from borgata.capo import escalation
from borgata.capo.dispatcher import (
    OUTPUT,
    DispatchError,
    crew_for,
    enqueue_capo,
    finish_lost,
    hit_dir_for,
)
from borgata.capo.runner import RUNNER_PID
from borgata.config import Settings, WireConfig
from borgata.db import chains, family, kickups, ledger, whispers
from borgata.db import hits as hits_repo
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db.connection import connect
from borgata.db.hits import Hit
from borgata.db.tx import transaction
from borgata.dossier import lint as dossier_lint
from borgata.dossier import racket_namespace
from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import Front, PrState, Trade
from borgata.plugins.registry import Registry
from borgata.underboss.agent import morning_word
from borgata.underboss.engine import control, p1, queue, rules
from borgata.wire.sender import send as wire_send

log = structlog.get_logger(__name__)

ACTOR = "underboss"
HEARTBEAT = "underboss_heartbeat"
RUNNER_GRACE_S = 120  # a claimed hit may take this long to write its runner pid
AUDIENCE_POLL_S = 0.5  # between ticks, how often to look for a spoken question
# Events that wake the racket's Consigliere. (`kickup` is for the Underboss agent: waking
# the Consigliere that sent it would loop.)
WAKE_TYPES = frozenset(
    {
        "job_deleted",
        "sitdown_dismissed",
        "job_sent_back",
        "pr_merged",
        "pr_rejected",
        "pr_changes_requested",
        "job_added",
        "hit_finished",
        "sitdown_answered",
        "flag_changed",
        "order",
        "raw_added",
        "wiki_edited",
    }
)

Spawner = Callable[[Settings, str], int]
# The Consigliere runs in its own process; the engine only knows its module name, so it
# never imports LLM libraries.
CONSIGLIERE_RUNNER = "borgata.consigliere.runner"
UNDERBOSS_RUNNER = "borgata.underboss.agent.runner"
AUDIENCE_RUNNER = "borgata.audience.turn"
CAPO_RUNNER = "borgata.capo.runner"
AGENT_ROLES = ("consigliere", "underboss")


def spawn_runner(settings: Settings, hit_id: str) -> int:
    """Start the Capo runner for a hit in its own session; returns its pid."""
    return _spawn_module(settings, hit_id, CAPO_RUNNER)


RUNNER_MODULES = {
    "capo": "borgata.capo.runner",
    "consigliere": CONSIGLIERE_RUNNER,
    "underboss": UNDERBOSS_RUNNER,
}


def spawn_consigliere(settings: Settings, hit_id: str) -> int:
    """Start one Consigliere tick in its own session; returns its pid."""
    return _spawn_module(settings, hit_id, CONSIGLIERE_RUNNER)


def spawn_underboss(settings: Settings, hit_id: str) -> int:
    """Start one Underboss agent tick in its own session; returns its pid."""
    return _spawn_module(settings, hit_id, UNDERBOSS_RUNNER)


def spawn_audience_runner(settings: Settings, hit_id: str) -> int:
    """Start one Audience turn. The engine does not import that module."""
    return _spawn_module(settings, hit_id, AUDIENCE_RUNNER)


def _spawn_module(settings: Settings, hit_id: str, module: str) -> int:
    hit_dir = hit_dir_for(settings, hit_id)
    hit_dir.mkdir(parents=True, exist_ok=True)
    with (hit_dir / "runner.log").open("a") as out:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                module,
                hit_id,
                "--settings-json",
                settings.model_dump_json(),
            ],
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    return proc.pid


@dataclass
class TickReport:
    started: list[str] = field(default_factory=list)
    ticks: list[str] = field(default_factory=list)
    p1: list[str] = field(default_factory=list)
    imported: list[str] = field(default_factory=list)
    boss: list[str] = field(default_factory=list)
    audience: list[str] = field(default_factory=list)
    prs: list[str] = field(default_factory=list)
    enqueued: list[str] = field(default_factory=list)
    rerouted: list[str] = field(default_factory=list)
    killed: list[str] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    wakes: set[str] = field(default_factory=set)
    whispers: int = 0


class Engine:
    def __init__(
        self,
        settings: Settings,
        registry: Registry,
        *,
        spawn: Spawner | None = None,
        spawn_tick: Spawner | None = None,
        spawn_boss: Spawner | None = None,
        spawn_audience: Spawner | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.cfg = settings.engine
        self.registry = registry
        # Resolved at call time so tests can swap the module-level spawners.
        self.spawn = spawn or (lambda st, h: spawn_runner(st, h))
        self.spawn_tick = spawn_tick or (lambda st, h: spawn_consigliere(st, h))
        self.spawn_boss = spawn_boss or (lambda st, h: spawn_underboss(st, h))
        self.spawn_audience = spawn_audience or (lambda st, h: spawn_audience_runner(st, h))
        self.clock = clock

    # ------------------------------------------------------------------ public

    def tick(self, conn: sqlite3.Connection) -> TickReport:
        now = self.clock()
        report = TickReport()
        if family.get(conn, "stopped") == "1":  # `borgata stop` is in progress or holding
            return report
        with transaction(conn):
            family.put(conn, HEARTBEAT, _iso(now))
        self._reconcile(conn, now, report)
        self._whispers(conn, report)
        self._stalls(conn, now, report)
        with transaction(conn):
            bank.maybe_reopen(conn, now)
        self._racket_rules(conn, now)
        self._poll_prs(conn, now, report)
        self._import_tasks(conn, now, report)
        self._p1(conn, now, report)  # P1s fire even while lying low
        if not family.lying_low(conn):
            self._wake_underboss(conn, now, report)
            if self.cfg.direct_dispatch:
                self._direct_dispatch(conn, now, report)
            else:
                self._wake_consiglieres(conn, now, report)
            self._start_queued(conn, now, report)
        return report

    def run(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        conn = connect(self.settings.db_path)
        log.info("engine_started", tick_s=self.cfg.tick_s)
        try:
            while not stop.is_set():
                try:
                    report = self.tick(conn)
                    if report.started or report.killed or report.lost or report.enqueued:
                        log.info("tick", **{k: v for k, v in vars(report).items() if v})
                except Exception:
                    log.exception("tick_failed")
                self._rest(stop, conn)
        finally:
            conn.close()

    def _rest(self, stop: threading.Event, conn: sqlite3.Connection) -> None:
        """Wait out the tick, but wake early when Don has asked and nobody is answering yet."""
        deadline = time.monotonic() + self.cfg.tick_s
        while not stop.wait(min(AUDIENCE_POLL_S, max(0.0, deadline - time.monotonic()))):
            if time.monotonic() >= deadline:
                return
            try:
                if _audience_unanswered(conn):
                    return
            except sqlite3.Error:
                log.exception("audience_poll_failed")

    # ------------------------------------------------------------------ steps

    def _reconcile(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        for hit in hits_repo.with_status(conn, "running"):
            if self._runner_alive(hit, now):
                continue
            with contextlib.suppress(ProcessLookupError, PermissionError, TypeError):
                if hit.pid and _alive(hit.pid):
                    os.killpg(hit.pid, 9)  # an orphaned claude whose runner died
            if hit.role == "capo":
                finish_lost(conn, self.settings, self.registry, hit.id)
            else:  # a lost agent tick: its checkpoint survives; the next wake resumes it
                with transaction(conn):
                    hits_repo.finish(conn, hit.id, status="killed", exit_reason="killed: lost")
                    ledger.write(
                        conn,
                        ACTOR,
                        "tick_lost",
                        racket_id=hit.racket_id,
                        detail={"hit": hit.id, "role": hit.role},
                    )
            report.lost.append(hit.id)
            log.warning("hit_lost", hit=hit.id)

    def _runner_alive(self, hit: Hit, now: datetime) -> bool:
        pid_file = hit_dir_for(self.settings, hit.id) / RUNNER_PID
        if not pid_file.is_file():
            started = _parse(hit.started_at) or now
            return (now - started).total_seconds() < RUNNER_GRACE_S
        try:
            pid = int(pid_file.read_text().strip())
        except ValueError:
            return False
        # Each role runs its own module; matching the right one guards against pid reuse.
        # (Matching the Capo module for every role made every agent tick look lost after
        # one engine tick, so a second tick of the same racket started beside it.)
        return _alive(pid, expect=_runner_expect(hit))

    def _whispers(self, conn: sqlite3.Connection, report: TickReport) -> None:
        rows = conn.execute(
            "SELECT * FROM whispers WHERE consumed_at IS NULL ORDER BY id LIMIT 500"
        ).fetchall()
        heard: list[str] = []
        for w in rows:
            payload = _json(w["payload"])
            hit_id = str(payload.get("hit") or "")
            if w["type"] == "kill_hit" and hit_id:
                if control.kill_hit(conn, self.settings, hit_id, "don", actor="don"):
                    report.killed.append(hit_id)
            elif w["type"] == "lay_low" and payload.get("on") and payload.get("now"):
                report.killed += control.lay_low(
                    conn, self.settings, on=True, now=True, actor="don"
                )
            elif w["type"] == "audience":
                heard.append(str(payload.get("id") or ""))
            elif w["type"] in WAKE_TYPES and w["racket_id"]:
                report.wakes.add(w["racket_id"])
        if rows:
            with transaction(conn):
                marks = ",".join("?" * len(rows))
                conn.execute(
                    f"UPDATE whispers SET consumed_at = ? WHERE id IN ({marks})",
                    (_iso(self.clock()), *(w["id"] for w in rows)),
                )
                for racket_id in report.wakes:
                    family.put(conn, f"consigliere_wake:{racket_id}", _iso(self.clock()))
                for qid in heard:
                    ledger.write(conn, ACTOR, "audience_heard", detail={"id": qid})
        report.whispers = len(rows)

    def _stalls(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        for hit in hits_repo.with_status(conn, "running"):
            if hit.role != "capo":
                continue
            if rules.stalled(self._last_activity(hit, now), now, self.cfg) and control.kill_hit(
                conn, self.settings, hit.id, "stall", actor=ACTOR
            ):
                report.killed.append(hit.id)

    def _last_activity(self, hit: Hit, now: datetime) -> datetime:
        stamps = [_parse(hit.started_at) or now]
        out = hit_dir_for(self.settings, hit.id) / OUTPUT
        if out.exists():
            stamps.append(_mtime(out))
        if hit.turf_path:
            stamps.append(_newest_file(Path(hit.turf_path)))
        return max(stamps)

    def _wake_consiglieres(
        self, conn: sqlite3.Connection, now: datetime, report: TickReport
    ) -> None:
        """Start a Consigliere tick for each racket that has news or is due (§8.2, §9)."""
        running = [h for h in hits_repo.with_status(conn, "running") if h.role in AGENT_ROLES]
        busy = {h.racket_id for h in running if h.role == "consigliere"}
        free = {
            "local": self.cfg.local_agent_lanes - sum(h.crew == "local" for h in running),
            "claude": self.cfg.claude_agent_lanes - sum(h.crew == "claude" for h in running),
        }
        due: list[tuple[bool, Racket]] = []
        for racket in rackets_repo.list_all(conn):
            if not racket.blessed or racket.status not in ("active", "sitdown"):
                continue
            if racket.id in busy:
                continue
            woken = family.get(conn, f"consigliere_wake:{racket.id}") is not None
            last = _parse(family.get(conn, f"consigliere_last_tick:{racket.id}"))
            scheduled = last is None or now - last > timedelta(hours=self.cfg.consigliere_tick_h)
            # Work that could start but nobody is on it: tick again soon (D-043).
            idle = last is None or now - last > timedelta(minutes=self.cfg.idle_work_tick_min)
            scheduled = scheduled or (idle and _startable_and_idle(conn, racket.id))
            if woken or scheduled:
                due.append((not woken, racket))  # woken rackets first
        due.sort(
            key=lambda wr: (
                wr[0],
                queue.sort_key(
                    wr[1], Job("", wr[1].id, ""), is_boosted=queue.boosted(conn, wr[1].id, now)
                ),
            )
        )
        for _, racket in due:
            crew = racket.consigliere_crew
            if free[crew] <= 0:
                continue
            model = (
                self.settings.crews.claude.api_model
                if crew == "claude"
                else self.settings.crews.local.model
            )
            with transaction(conn):
                hit_id = hits_repo.create(
                    conn,
                    role="consigliere",
                    model=model,
                    racket_id=racket.id,
                    job_id=None,
                    crew=crew,
                )
                hits_repo.claim_start(conn, hit_id)
                family.delete(conn, f"consigliere_wake:{racket.id}")
                ledger.write(
                    conn, ACTOR, "consigliere_woken", racket_id=racket.id, detail={"hit": hit_id}
                )
            self.spawn_tick(self.settings, hit_id)
            report.ticks.append(hit_id)
            free[crew] -= 1

    def _p1(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        """Only the engine decides a P1 fires (§8.6). The agent may word it within
        `p1_word_s`; then the template goes out regardless (D-016)."""
        alerts = p1.evaluate(conn, now, self.settings.p1)
        dedupe = timedelta(hours=self.settings.wire.dedupe_hours)
        with transaction(conn):
            for alert in alerts:
                key = f"p1_pending:{alert.dedupe_key}"
                if (
                    family.get(conn, key) is not None
                    or _sent_since(conn, alert.dedupe_key, now - dedupe)
                    or _backing_off(conn, alert.dedupe_key, now, self.settings.wire)
                ):
                    continue
                family.put_json(conn, key, {**asdict(alert), "at": _iso(now)})
                family.put(conn, "underboss_wake", "p1")
            p1.mark_evaluated(conn, now)
        for row in conn.execute("SELECT key, value FROM family WHERE key LIKE 'p1_pending:%'"):
            dedupe_key = row["key"].removeprefix("p1_pending:")
            alert = json.loads(row["value"])
            worded = family.get(conn, f"p1_text:{dedupe_key}")
            waited = (now - (_parse(alert.get("at")) or now)).total_seconds()
            if worded is None and waited < self.cfg.p1_word_s:
                continue
            wire = self.settings.wire
            outcome = wire_send(
                conn,
                level="P1",
                dedupe_key=dedupe_key,
                message=worded or alert["text"],
                racket_id=alert.get("racket_id"),
                channels=wire.channels,
                urgent=bool(alert.get("wake")),
                wake_channels=wire.wake_channels,
                config=wire,
                registry=self.registry,
                now=now,
                actor=ACTOR,
            )
            with transaction(conn):
                family.delete(conn, row["key"])
                family.delete(conn, f"p1_text:{dedupe_key}")
            report.p1.append(f"{dedupe_key}:{outcome.status}")

    def _wake_underboss(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        """The Underboss agent ticks for P1 wording, the Morning Word, alarming kick-ups,
        Don's family answers, and every `underboss_tick_h` (§8.9). An open Audience
        question takes the same lane first (§8.10)."""
        running = [h for h in hits_repo.with_status(conn, "running") if h.role in AGENT_ROLES]
        if any(h.role == "underboss" for h in running):
            return
        crew = self.cfg.underboss_crew
        lanes = self.cfg.local_agent_lanes if crew == "local" else self.cfg.claude_agent_lanes
        if sum(h.crew == crew for h in running) >= lanes:
            return
        if _open_audience(conn):
            self._start_audience(conn, report)
            return
        if not self.cfg.underboss_agent:
            return
        last = _parse(family.get(conn, "underboss_last_tick"))
        reasons = []
        if family.get(conn, "underboss_wake"):
            reasons.append(family.get(conn, "underboss_wake"))
        local = now.astimezone()
        if local.hour >= self.cfg.morning_hour and not morning_word.written_today(
            conn, now.date().isoformat()
        ):
            reasons.append("morning")
        since = _iso(last) if last else _iso(now - timedelta(hours=24))
        alarming = conn.execute(
            "SELECT COUNT(*) FROM kickups WHERE created_at > ? AND (kind IN "
            "('blocked','risk','sitdown_required') OR urgency = 'high')",
            (since,),
        ).fetchone()[0]
        if alarming:
            reasons.append("kickups")
        if last is None or now - last > timedelta(hours=self.cfg.underboss_tick_h):
            reasons.append("schedule")
        if not reasons:
            return
        if "p1" not in reasons and _consigliere_waiting(conn, crew, running):
            # A racket has news (e.g. Don just added a job): its Consigliere takes the shared
            # lane first. Nothing is lost; these reasons still hold on the next loop.
            return
        model = (
            self.settings.crews.claude.api_model
            if crew == "claude"
            else self.settings.crews.local.model
        )
        with transaction(conn):
            hit_id = hits_repo.create(
                conn, role="underboss", model=model, racket_id=None, job_id=None, crew=crew
            )
            hits_repo.claim_start(conn, hit_id)
            family.delete(conn, "underboss_wake")
            # Mark the tick now so a slow agent isn't woken again for the same reasons.
            family.put(conn, "underboss_last_tick", _iso(now))
            ledger.write(conn, ACTOR, "underboss_woken", detail={"hit": hit_id, "reasons": reasons})
        self.spawn_boss(self.settings, hit_id)
        report.boss.append(hit_id)

    def _start_audience(self, conn: sqlite3.Connection, report: TickReport) -> None:
        """One spoken question uses the agent lane, and does not reset the family schedule."""
        crew = self.cfg.underboss_crew
        model = (
            self.settings.crews.claude.api_model
            if crew == "claude"
            else self.settings.crews.local.model
        )
        with transaction(conn):
            hit_id = hits_repo.create(
                conn, role="underboss", model=model, racket_id=None, job_id=None, crew=crew
            )
            hits_repo.claim_start(conn, hit_id)
            ledger.write(conn, ACTOR, "audience_woken", detail={"hit": hit_id})
        self.spawn_audience(self.settings, hit_id)
        report.audience.append(hit_id)

    def _import_tasks(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        """Hourly: open tasks labelled for Borgata on each racket's front become jobs (D-029)."""
        last = _parse(family.get(conn, "tasks_imported_at"))
        if last and now - last < timedelta(hours=1):
            return
        with transaction(conn):
            family.put(conn, "tasks_imported_at", _iso(now))
        for racket in rackets_repo.list_all(conn):
            label = importer.label_for(racket)
            if not label or not racket.blessed or racket.status != "active":
                continue
            try:
                report.imported += importer.import_tasks(
                    conn, racket, self.registry, label, actor=ACTOR
                )
            except Exception as exc:  # host down or CLI missing: try again next hour
                log.warning("task_import_failed", racket=racket.id, error=str(exc)[:200])

    def _poll_prs(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        """Merged PRs finish their job; rejected ones go back to the Consigliere (§8.1)."""
        last = _parse(family.get(conn, "prs_polled_at"))
        if last and now - last < timedelta(minutes=self.cfg.pr_poll_min):
            return
        with transaction(conn):
            family.put(conn, "prs_polled_at", _iso(now))
        rows = conn.execute(
            "SELECT id, racket_id, pr_url FROM jobs "
            "WHERE status = 'in_review' AND pr_url IS NOT NULL"
        ).fetchall()
        for row in rows:
            racket = rackets_repo.get(conn, row["racket_id"])
            if racket is None:
                continue
            try:
                front = cast(Front, self.registry.get("fronts", racket.front))
                state = front.pr_state(row["pr_url"])
            except Exception as exc:  # host down, auth expired: try again next poll
                log.warning("pr_poll_failed", job=row["id"], error=str(exc)[:200])
                continue
            if self._pr_changed(conn, racket, row["id"], row["pr_url"], state):
                report.prs.append(row["id"])

    def _pr_changed(
        self, conn: sqlite3.Connection, racket: Racket, job_id: str, pr_url: str, state: PrState
    ) -> bool:
        """Apply one PR's state. `changes_requested` sends the job back like a rejection but
        keeps its PR, so the next push updates it (D-027); each request is acted on once."""
        seen_key = f"pr_review_seen:{job_id}"
        kind = getattr(state, "state", None)
        if kind == "open":
            if family.get(conn, seen_key) is not None:  # the request was dealt with
                with transaction(conn):
                    family.delete(conn, seen_key)
            return False
        if kind == "changes_requested" and family.get(conn, seen_key) == (state.review or ""):
            return False  # already sent back for this review; waiting for a new one
        if kind not in ("merged", "rejected", "changes_requested"):
            log.warning("pr_state_unknown", job=job_id, state=str(kind)[:50])
            return False
        with transaction(conn):
            if kind == "merged":
                jobs_repo.set_status(conn, job_id, "done")
                rackets_repo.touch_progress(conn, racket.id)
                kickups.add(conn, racket.id, "done", "A PR was merged.")
                whispers.add(conn, "pr_merged", racket_id=racket.id, job_id=job_id)
                family.delete(conn, seen_key)
            else:
                jobs_repo.set_status(conn, job_id, "ready")
                fallback = (
                    "Changes were requested on the PR."
                    if kind == "changes_requested"
                    else "PR closed without feedback."
                )
                family.put(conn, f"pr_feedback:{job_id}", (state.feedback or fallback)[:4000])
                if kind == "changes_requested":
                    family.put(conn, seen_key, state.review or "")
                    whispers.add(conn, "pr_changes_requested", racket_id=racket.id, job_id=job_id)
                else:
                    family.delete(conn, seen_key)
                    whispers.add(conn, "pr_rejected", racket_id=racket.id, job_id=job_id)
            ledger.write(
                conn,
                ACTOR,
                f"pr_{kind}",
                racket_id=racket.id,
                job_id=job_id,
                detail={"url": pr_url},
            )
        return True

    def _racket_rules(self, conn: sqlite3.Connection, now: datetime) -> None:
        for racket in rackets_repo.list_all(conn):
            if not racket.blessed or racket.status != "active":
                continue
            jobs = jobs_repo.list_for_racket(conn, racket.id)
            ready = [j for j in jobs if j.status == "ready"]
            oldest_ready = min((_parse(j.created_at) or now for j in ready), default=None)
            if rules.starving(oldest_ready, now, self.cfg) and not queue.boosted(
                conn, racket.id, now
            ):
                with transaction(conn):
                    family.put(conn, f"boost:{racket.id}", _iso(now + timedelta(hours=2)))
                    ledger.write(
                        conn,
                        ACTOR,
                        "racket_boosted",
                        racket_id=racket.id,
                        detail={"reason": "starvation"},
                    )
            self._stale_check(conn, racket, jobs, now)
            self._weekly_lint(conn, racket, now)
            self._close_umbrellas(conn, racket)

    def _weekly_lint(self, conn: sqlite3.Connection, racket: Racket, now: datetime) -> None:
        """Dossier lint once a week per racket (§7.4); findings land in family state."""
        key = f"dossier_linted_at:{racket.id}"
        last = _parse(family.get(conn, key))
        if last and now - last < timedelta(days=7):
            return
        if not (racket.dossier_path / "wiki").is_dir():
            return
        with transaction(conn):
            family.put(conn, key, _iso(now))
        try:
            dossier_lint.lint(conn, racket_namespace(racket.id), racket.dossier_path, actor=ACTOR)
        except Exception as exc:  # a broken page must not stop the engine
            log.warning("dossier_lint_failed", racket=racket.id, error=str(exc)[:200])

    def _stale_check(
        self, conn: sqlite3.Connection, racket: Racket, jobs: list[Job], now: datetime
    ) -> None:
        open_jobs = [j for j in jobs if j.status not in ("done", "cancelled")]
        oldest_open = min((_parse(j.created_at) or now for j in open_jobs), default=None)
        last = _parse(
            conn.execute(
                "SELECT last_progress_at FROM rackets WHERE id = ?", (racket.id,)
            ).fetchone()[0]
        )
        if not rules.stale(
            open_jobs=len(open_jobs),
            last_progress=last,
            oldest_open=oldest_open,
            now=now,
            cfg=self.cfg,
        ):
            return
        key = f"stale_kicked:{racket.id}"
        kicked = _parse(family.get(conn, key))
        if kicked and now - kicked < timedelta(hours=self.cfg.stale_racket_h):
            return
        with transaction(conn):
            family.put(conn, key, _iso(now))
            kickups.add(
                conn,
                racket.id,
                "risk",
                "No progress for a day with open jobs.",
                urgency="normal",
                metrics={"open_jobs": len(open_jobs)},
            )
            ledger.write(conn, ACTOR, "racket_stale", racket_id=racket.id)

    def _direct_dispatch(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        """Send ready jobs to Capos ourselves (D-007), no more than the lanes can start."""
        running = [
            h.crew
            for h in hits_repo.with_status(conn, "running", "queued")
            if h.role == "capo" and h.crew
        ]
        lanes = rules.capo_lanes(cast(list[CrewName], running), self.cfg)
        if lanes.local <= 0 and lanes.claude <= 0:
            return
        candidates = self._ready_candidates(conn, now)
        for racket, job in candidates:
            trade = cast(Trade, self.registry.get("trades", racket.trade))
            floor_name, verdict = escalation.effective_floor(
                conn, racket, job, trade, self.settings.limits.capo_retries_local
            )
            floor = cast(CrewName, floor_name)
            if verdict == "exhausted" or not lanes.free(floor):
                continue
            try:
                queued = enqueue_capo(
                    conn, self.settings, self.registry, job.id, floor, actor=ACTOR
                )
            except DispatchError:
                continue
            report.enqueued.append(queued.hit_id)
            lanes = lanes.take(queued.crew)

    def _close_umbrellas(self, conn: sqlite3.Connection, racket: Racket) -> None:
        """A split job whose children are all finished is done (D-043)."""
        for job_id in chains.close_finished_parents(conn, racket.id):
            with transaction(conn):
                jobs_repo.set_status(conn, job_id, "done")
                ledger.write(
                    conn,
                    ACTOR,
                    "job_done",
                    racket_id=racket.id,
                    job_id=job_id,
                    detail={"why": "all its child tasks finished"},
                )
                whispers.add(conn, "job_done", racket_id=racket.id, job_id=job_id)

    def _ready_candidates(
        self, conn: sqlite3.Connection, now: datetime
    ) -> list[tuple[Racket, Job]]:
        items: list[tuple[Racket, Job]] = []
        boosted: set[str] = set()
        for racket in rackets_repo.list_all(conn):
            if not racket.blessed or racket.status != "active":
                continue
            if queue.boosted(conn, racket.id, now):
                boosted.add(racket.id)
            # Until the Consigliere triages (Phase 3), Don's backlog counts as ready (D-007).
            for status in ("ready", "backlog"):
                items += [
                    (racket, j)
                    for j in jobs_repo.list_for_racket(conn, racket.id, status)
                    if chains.why_not_start(conn, j.id) is None  # chains (D-043)
                ]
        return queue.ordered(items, boosted)

    def _start_queued(self, conn: sqlite3.Connection, now: datetime, report: TickReport) -> None:
        running = [
            h.crew for h in hits_repo.with_status(conn, "running") if h.role == "capo" and h.crew
        ]
        lanes = rules.capo_lanes(cast(list[CrewName], running), self.cfg)
        state = bank.state(conn)
        for hit, racket, job in self._queued_in_order(conn, now):
            trade = cast(Trade, self.registry.get("trades", racket.trade))
            floor_name, _ = escalation.effective_floor(
                conn, racket, job, trade, self.settings.limits.capo_retries_local
            )
            route = rules.route_queued(
                crew=cast(CrewName, hit.crew),
                floor=cast(CrewName, floor_name),
                priority=racket.priority,
                allow_escalation=racket.allow_escalation,
                bank=state,
                lanes=lanes,
                waited_min=rules.waited_minutes(_queued_at(conn, hit, now), now),
                cfg=self.cfg,
            )
            if route.changed:
                model = crew_for(self.settings, self.registry, route.crew).model
                with transaction(conn):
                    if hits_repo.set_crew(conn, hit.id, route.crew, model):
                        ledger.write(
                            conn,
                            ACTOR,
                            "crew_rerouted",
                            racket_id=racket.id,
                            job_id=job.id,
                            detail={"hit": hit.id, "from": hit.crew, "to": route.crew},
                        )
                        report.rerouted.append(hit.id)
            if not route.start:
                continue
            with transaction(conn):
                claimed = hits_repo.claim_start(conn, hit.id)
            if not claimed:
                continue
            self.spawn(self.settings, hit.id)
            report.started.append(hit.id)
            lanes = lanes.take(route.crew)

    def _queued_in_order(
        self, conn: sqlite3.Connection, now: datetime
    ) -> list[tuple[Hit, Racket, Job]]:
        out: list[tuple[Hit, Racket, Job]] = []
        boosted: set[str] = set()
        for hit in hits_repo.with_status(conn, "queued"):
            if hit.role != "capo" or not hit.job_id or not hit.racket_id:
                continue
            racket = rackets_repo.get(conn, hit.racket_id)
            job = jobs_repo.get(conn, hit.job_id)
            if racket is None or job is None or racket.status != "active":
                continue
            if queue.boosted(conn, racket.id, now):
                boosted.add(racket.id)
            out.append((hit, racket, job))
        order = {
            id(rj[1]): i for i, rj in enumerate(queue.ordered([(r, j) for _, r, j in out], boosted))
        }
        return sorted(out, key=lambda hrj: order[id(hrj[2])])


# ---------------------------------------------------------------------- helpers


def _sent_since(conn: sqlite3.Connection, dedupe_key: str, since: datetime) -> bool:
    row = conn.execute(
        "SELECT 1 FROM wires WHERE dedupe_key = ? AND status = 'sent' AND created_at >= ? LIMIT 1",
        (dedupe_key, _iso(since)),
    ).fetchone()
    return row is not None


def _consigliere_waiting(conn: sqlite3.Connection, crew: str, running: list[Hit]) -> bool:
    """A woken Consigliere on `crew` that isn't already ticking (#104)."""
    busy = {h.racket_id for h in running if h.role == "consigliere"}
    for racket in rackets_repo.list_all(conn):
        if (
            racket.blessed
            and racket.status in ("active", "sitdown")
            and racket.consigliere_crew == crew
            and racket.id not in busy
            and family.get(conn, f"consigliere_wake:{racket.id}") is not None
        ):
            return True
    return False


def retry_wait(failures: int, base_minutes: float, cap_hours: float) -> timedelta:
    """How long a failed P1 waits before its next try: base, 2x, 4x … up to the cap (#103)."""
    if failures <= 0:
        return timedelta(0)
    minutes = base_minutes * 2 ** min(failures - 1, 20)
    return min(timedelta(minutes=minutes), timedelta(hours=cap_hours))


def _backing_off(
    conn: sqlite3.Connection, dedupe_key: str, now: datetime, wire: WireConfig
) -> bool:
    """A P1 whose last wire failed is retried, never dropped, but with a growing wait.

    Without this a dead channel re-fired (and re-worded) the same alert every loop.
    Failures are counted since the key's last successful send, within the dedupe window.
    """
    since = now - timedelta(hours=wire.dedupe_hours)
    row = conn.execute(
        "SELECT COUNT(*) AS n, MAX(created_at) AS last FROM wires "
        "WHERE dedupe_key = ? AND status = 'failed' AND created_at >= ? AND created_at > "
        "COALESCE((SELECT MAX(created_at) FROM wires "
        "WHERE dedupe_key = ? AND status = 'sent'), '')",
        (dedupe_key, _iso(since), dedupe_key),
    ).fetchone()
    last = _parse(row["last"]) if row and row["last"] else None
    if last is None:
        return False
    return now - last < retry_wait(row["n"], wire.retry_minutes, wire.dedupe_hours)


def _queued_at(conn: sqlite3.Connection, hit: Hit, now: datetime) -> datetime:
    row = conn.execute(
        "SELECT ts FROM ledger WHERE action = 'capo_sent' AND detail LIKE ? ORDER BY id LIMIT 1",
        (f'%"hit": "{hit.id}"%',),
    ).fetchone()
    return (_parse(row["ts"]) if row else None) or now


def _startable_and_idle(conn: sqlite3.Connection, racket_id: str) -> bool:
    """The racket has a job that may start now and no Capo queued or running."""
    busy = conn.execute(
        "SELECT 1 FROM hits WHERE racket_id = ? AND role = 'capo' "
        "AND status IN ('queued', 'running')",
        (racket_id,),
    ).fetchone()
    if busy is not None:
        return False
    for (job_id,) in conn.execute(
        "SELECT id FROM jobs WHERE racket_id = ? AND status IN ('backlog', 'ready')", (racket_id,)
    ).fetchall():
        if chains.why_not_start(conn, job_id) is None:
            return True
    return False


def _audience_unanswered(conn: sqlite3.Connection) -> bool:
    """An open spoken question, and no Underboss hit running that could be on it."""
    return (
        _open_audience(conn)
        and not conn.execute(
            "SELECT 1 FROM hits WHERE role = 'underboss' AND status = 'running' LIMIT 1"
        ).fetchone()
    )


def _open_audience(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM questions WHERE status = 'open' AND channel = 'audience' LIMIT 1"
    ).fetchone()
    return row is not None


def _runner_expect(hit: Hit) -> str | tuple[str, ...]:
    """Process command fragment that proves this pid is still our runner."""
    name = RUNNER_MODULES.get(hit.role, CAPO_RUNNER)
    if hit.role == "underboss":
        return (name, AUDIENCE_RUNNER)
    return name


def _alive(pid: int, expect: str | tuple[str, ...] | None = None) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if expect is None:
        return True
    names = (expect,) if isinstance(expect, str) else expect
    out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    return any(name in out.stdout for name in names)


def _newest_file(root: Path) -> datetime:
    newest = 0.0
    if root.is_dir():
        for path in root.rglob("*"):
            if ".git" in path.parts:
                continue
            with contextlib.suppress(OSError):
                newest = max(newest, path.stat().st_mtime)
    return datetime.fromtimestamp(newest, UTC)


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _json(raw: str | None) -> dict[str, object]:
    try:
        value = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}
