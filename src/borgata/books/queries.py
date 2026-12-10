"""Read-side views for the Books pages. Plain SQL over the family's SQLite, no writes."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from borgata.books import state
from borgata.clock import now_iso
from borgata.db import chains
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db.hits import Hit
from borgata.models import Job, Racket

IN_PROGRESS = ("in_progress", "vetting", "in_review")
UPCOMING = ("backlog", "ready")
CLOSED = ("done", "cancelled")  # everything else counts as an open job
STALE_AFTER = timedelta(hours=24)
RECENT_HITS = 20


@dataclass(frozen=True)
class BoardRow:
    """One racket on the home board: its flags, three columns and badges (§13)."""

    racket: Racket
    done_today: list[Job]
    in_progress: list[Job]
    upcoming: list[Job]
    sitdowns_open: int
    blocked: int
    stale: bool
    running_hits: int


@dataclass(frozen=True)
class AudiencePresence:
    """What the Ask Jimmy panel shows. `phase` drives the orb. `brain` is who answers."""

    phase: str
    line: str
    brain: str = ""


@dataclass(frozen=True)
class FamilyView:
    lying_low: bool
    bank_open: bool
    claude_spend_today: float
    morning_word: dict[str, Any] | None
    audience_muted: bool


@dataclass(frozen=True)
class Sitdown:
    id: str
    job_id: str | None
    question: str
    context: str | None
    options: list[str]
    urgency: str
    created_at: str
    job_title: str | None = None
    # Earlier sit-downs on the same job, oldest first: what was asked and what Don said.
    history: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class HitView:
    hit: Hit
    racket_name: str | None
    job_title: str | None
    branch: str | None
    pr_url: str | None
    duration_s: float | None

    @property
    def structured(self) -> dict[str, Any]:
        s = (self.hit.result or {}).get("structured")
        return s if isinstance(s, dict) else {}


@dataclass(frozen=True)
class LedgerRow:
    id: int
    ts: str
    actor: str
    job_id: str | None
    action: str
    detail: str | None


def today_utc() -> str:
    """The start of Don's local day as a stored (UTC, ISO-8601) timestamp: anything at or
    after it happened "today" on his clock (D-047)."""
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def family_view(conn: sqlite3.Connection) -> FamilyView:
    word = state.get_json(conn, state.MORNING_WORD)
    spend = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM hits WHERE crew = 'claude' AND ended_at >= ?",
        (today_utc(),),
    ).fetchone()[0]
    return FamilyView(
        lying_low=state.lying_low(conn),
        bank_open=state.bank_open(conn),
        claude_spend_today=float(spend),
        morning_word=word if isinstance(word, dict) and word.get("text") else None,
        audience_muted=state.audience_muted(conn),
    )


# The mic being open is one state. "follow" (no need to say his name) looks and reads
# the same as "listening": one line, the same wave.
_EAR_LINES = {
    "listening": "Listening.",
    "follow": "Listening.",
    "hearing": "Heard you.",
    "thinking": "Jimmy heard you.",
    "speaking": "Jimmy is speaking.",
    "trouble": "Speech recognition failed. The mic is still open.",
}
_SHOW_AS = {"follow": "listening"}
# Listening heartbeats every pass. Hearing, thinking and speaking block the ear
# (the speech model, then Qwen), so those phases stay on the Books much longer.
_EAR_FRESH = {
    "listening": timedelta(seconds=8),
    "follow": timedelta(seconds=8),
    "hearing": timedelta(minutes=3),
    "thinking": timedelta(minutes=3),
    "speaking": timedelta(minutes=2),
    "trouble": timedelta(seconds=30),
}


_BRAINS = {"qwen": "Qwen", "lfm": "LFM → Qwen", "lfm_only": "LFM"}


def audience_presence(conn: sqlite3.Connection, now: datetime | None = None) -> AudiencePresence:
    """Mute, lay low and stop win. Otherwise the ear's last heartbeat, if it is fresh."""
    now = now or datetime.now(UTC)
    brain = _BRAINS.get(state.get(conn, "jimmy_brain") or "", "Qwen")
    if state.get(conn, "stopped") == "1":
        return AudiencePresence("closed", "The mic is closed.", brain)
    if state.lying_low(conn):
        return AudiencePresence("closed", "The mic is closed while the family is lying low.", brain)
    if state.audience_muted(conn):
        return AudiencePresence("muted", "The mic is muted.", brain)
    raw = state.get_json(conn, state.AUDIENCE_EAR)
    name = raw.get("phase") if isinstance(raw, dict) else None
    phase = name if isinstance(name, str) else ""
    heard = _parse(raw.get("at")) if isinstance(raw, dict) else None
    window = _EAR_FRESH.get(phase, timedelta(seconds=8))
    fresh = heard is not None and now - heard <= window
    if fresh and phase in _EAR_LINES:
        return AudiencePresence(_SHOW_AS.get(phase, phase), _EAR_LINES[phase], brain)
    return AudiencePresence("quiet", "Jimmy isn't listening. Type here.", brain)


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        heard = datetime.fromisoformat(value)
    except ValueError:
        return None
    if heard.tzinfo is None:
        heard = heard.replace(tzinfo=UTC)
    return heard


def board(conn: sqlite3.Connection) -> list[BoardRow]:
    """Every racket, archived ones last."""
    rackets = rackets_repo.list_all(conn)
    rackets.sort(key=lambda r: r.status == "archived")
    return [_board_row(conn, r) for r in rackets]


def _board_row(conn: sqlite3.Connection, racket: Racket) -> BoardRow:
    jobs = jobs_repo.list_for_racket(conn, racket.id)
    today = today_utc()
    done_today = [
        Job.from_row(r)
        for r in conn.execute(
            "SELECT * FROM jobs WHERE racket_id = ? AND status = 'done' AND done_at >= ? "
            "ORDER BY done_at DESC",
            (racket.id, today),
        )
    ]
    quiet = racket.status == "paused"  # D-033: a paused racket raises no flags
    return BoardRow(
        racket=racket,
        done_today=done_today,
        in_progress=[j for j in jobs if j.status in IN_PROGRESS],
        upcoming=[j for j in jobs if j.status in UPCOMING],
        sitdowns_open=0
        if quiet
        else _count(
            conn, "SELECT COUNT(*) FROM sitdowns WHERE racket_id = ? AND status = 'open'", racket.id
        ),
        blocked=0 if quiet else sum(1 for j in jobs if j.status == "blocked"),
        stale=not quiet and is_stale(conn, racket.id),
        running_hits=_count(
            conn, "SELECT COUNT(*) FROM hits WHERE racket_id = ? AND status = 'running'", racket.id
        ),
    )


def is_stale(conn: sqlite3.Connection, racket_id: str, now: datetime | None = None) -> bool:
    """Open jobs and no progress for 24 h (§9). With no progress yet, the oldest open job counts."""
    placeholders = ", ".join("?" for _ in CLOSED)
    oldest_open = conn.execute(
        f"SELECT MIN(created_at) FROM jobs WHERE racket_id = ? AND status NOT IN ({placeholders})",
        (racket_id, *CLOSED),
    ).fetchone()[0]
    if oldest_open is None:
        return False
    last = conn.execute(
        "SELECT last_progress_at FROM rackets WHERE id = ?", (racket_id,)
    ).fetchone()[0]
    cutoff = (now or parse_ts(now_iso())) - STALE_AFTER
    return parse_ts(last or oldest_open) < cutoff


def racket_meta(conn: sqlite3.Connection, racket_id: str) -> dict[str, str | None]:
    """Timestamps the Racket model doesn't carry."""
    row = conn.execute(
        "SELECT last_progress_at, created_at, updated_at FROM rackets WHERE id = ?", (racket_id,)
    ).fetchone()
    return dict(row) if row else {}


def open_sitdowns(conn: sqlite3.Connection, racket_id: str) -> list[Sitdown]:
    rows = conn.execute(
        "SELECT s.*, j.title AS job_title FROM sitdowns s LEFT JOIN jobs j ON j.id = s.job_id "
        "WHERE s.racket_id = ? AND s.status = 'open' ORDER BY s.created_at",
        (racket_id,),
    ).fetchall()
    return [
        Sitdown(
            id=r["id"],
            job_id=r["job_id"],
            question=r["question"],
            context=r["context"],
            options=_options(r["options"]),
            urgency=r["urgency"],
            created_at=r["created_at"],
            job_title=r["job_title"],
            history=sitdown_history(conn, r["job_id"], before=r["created_at"]),
        )
        for r in rows
    ]


def sitdown_history(
    conn: sqlite3.Connection, job_id: str | None, *, before: str
) -> tuple[dict[str, Any], ...]:
    """The job's earlier answered sit-downs, oldest first (none for racket-wide ones)."""
    if job_id is None:
        return ()
    rows = conn.execute(
        "SELECT question, answer, created_at, answered_at FROM sitdowns "
        "WHERE job_id = ? AND status = 'answered' AND created_at < ? ORDER BY created_at",
        (job_id, before),
    ).fetchall()
    return tuple(dict(r) for r in rows)


def _options(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


_HIT_SELECT = """
SELECT hits.*, rackets.name AS racket_name, jobs.title AS job_title,
       jobs.branch AS job_branch, jobs.pr_url AS job_pr_url
FROM hits
LEFT JOIN rackets ON rackets.id = hits.racket_id
LEFT JOIN jobs ON jobs.id = hits.job_id
"""


def recent_hits(conn: sqlite3.Connection, racket_id: str) -> list[HitView]:
    rows = conn.execute(
        _HIT_SELECT + "WHERE hits.racket_id = ? ORDER BY hits.rowid DESC LIMIT ?",
        (racket_id, RECENT_HITS),
    ).fetchall()
    return [_hit_view(r) for r in rows]


def live_hits(conn: sqlite3.Connection) -> list[HitView]:
    """Running and queued hits across every racket, running first."""
    rows = conn.execute(
        _HIT_SELECT + "WHERE hits.status IN ('running', 'queued') "
        "ORDER BY hits.status = 'queued', hits.rowid"
    ).fetchall()
    return [_hit_view(r) for r in rows]


def _hit_view(row: sqlite3.Row) -> HitView:
    hit = Hit.from_row(row)
    duration = None
    if hit.started_at and hit.ended_at:
        duration = (parse_ts(hit.ended_at) - parse_ts(hit.started_at)).total_seconds()
    return HitView(
        hit=hit,
        racket_name=row["racket_name"],
        job_title=row["job_title"],
        branch=row["job_branch"],
        pr_url=row["job_pr_url"],
        duration_s=duration,
    )


def tick_log(
    conn: sqlite3.Connection, racket_id: str, *, page: int, page_size: int
) -> tuple[list[LedgerRow], int]:
    """The Consigliere's ledger rows for one racket, newest first, and the total count."""
    actor = f"consigliere:{racket_id}"
    total = _count(conn, "SELECT COUNT(*) FROM ledger WHERE actor = ?", actor)
    rows = conn.execute(
        "SELECT id, ts, actor, job_id, action, detail FROM ledger WHERE actor = ? "
        "ORDER BY id DESC LIMIT ? OFFSET ?",
        (actor, page_size, max(page, 0) * page_size),
    ).fetchall()
    return [LedgerRow(**dict(r)) for r in rows], total


def lint_findings(conn: sqlite3.Connection, racket_id: str) -> list[Any] | None:
    value = state.get_json(conn, state.lint_key(racket_id))
    return value if isinstance(value, list) else None


def max_ledger_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ledger").fetchone()[0])


def _count(conn: sqlite3.Connection, sql: str, *params: object) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def family_sitdowns(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Open family-level sit-downs raised by the Underboss agent (§8.9)."""
    rows = conn.execute(
        "SELECT id, question, options, urgency, created_at FROM family_sitdowns "
        "WHERE status = 'open' AND (racket_id IS NULL OR racket_id NOT IN "
        "(SELECT id FROM rackets WHERE status = 'paused')) ORDER BY created_at"
    ).fetchall()
    return [{**dict(r), "options": json.loads(r["options"] or "[]")} for r in rows]


def questions(conn: sqlite3.Connection, limit: int = 5) -> list[dict[str, Any]]:
    """Don's latest questions to the Underboss, newest first, with answers when ready."""
    rows = conn.execute(
        "SELECT id, question, answer, spoken, status, answered_by, channel, created_at, "
        "answered_at FROM questions ORDER BY created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


BOARD_COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("todo", "To do", ("backlog", "ready")),
    ("doing", "In progress", ("in_progress", "vetting")),
    ("review", "Review", ("in_review",)),
    ("blocked", "Needs you", ("blocked", "sitdown", "failed")),
    ("done", "Done", ("done",)),
)


def racket_board(conn: sqlite3.Connection, racket_id: str) -> list[dict[str, Any]]:
    """The racket's jobs as kanban columns (cancelled jobs are hidden; Done shows the last 20)."""
    rows = conn.execute(
        "SELECT * FROM jobs WHERE racket_id = ? AND status != 'cancelled' "
        f"AND title NOT LIKE '{ONBOARDING_LIKE}' ORDER BY priority, created_at",
        (racket_id,),
    ).fetchall()
    # Capo hits waiting for a lane, or running: "queued for the local crew" / "running".
    lanes = {
        r[0]: ("queued" if r[1] == "queued" else "running") + f" · {r[2] or '?'} crew"
        for r in conn.execute(
            "SELECT job_id, status, crew FROM hits WHERE racket_id = ? AND role = 'capo' "
            "AND status IN ('queued', 'running')",
            (racket_id,),
        )
    }
    # Ready jobs whose latest sit-down Don answered: shown as "answered · next up".
    answered = {
        r[0]
        for r in conn.execute(
            "SELECT s.job_id FROM sitdowns s WHERE s.racket_id = ? AND s.status = 'answered' "
            "AND s.created_at = (SELECT MAX(created_at) FROM sitdowns t WHERE t.job_id = s.job_id)",
            (racket_id,),
        )
    }
    columns = []
    for key, title, statuses in BOARD_COLUMNS:
        jobs = [dict(r) for r in rows if r["status"] in statuses]
        if key == "done":
            jobs = sorted(jobs, key=lambda j: j.get("done_at") or "", reverse=True)[:20]
        for j in jobs:
            j["local_review"] = bool(j.get("pr_url") and str(j["pr_url"]).startswith("local://"))
            j["answered"] = j["status"] == "ready" and j["id"] in answered
            j["waits"] = (
                chains.why_not_start(conn, j["id"]) if j["status"] in ("backlog", "ready") else None
            )
            j["lane"] = lanes.get(j["id"])
        columns.append({"key": key, "title": title, "jobs": jobs})
    return columns


ONBOARDING_LIKE = "Onboarding:%"  # the job Borgata creates itself (recruiter.onboarding_job)


def onboarding(conn: sqlite3.Connection, racket_id: str) -> dict[str, Any] | None:
    """The racket's onboarding job, which runs by itself and stays off the board (D-038)."""
    row = conn.execute(
        "SELECT id, status FROM jobs WHERE racket_id = ? AND title LIKE ? AND status != "
        "'cancelled' ORDER BY created_at DESC LIMIT 1",
        (racket_id, ONBOARDING_LIKE),
    ).fetchone()
    return dict(row) if row else None


def setup_checklist(
    conn: sqlite3.Connection, racket: Any, raw_count: int, page_count: int
) -> list[dict[str, Any]]:
    """Where a newly added racket stands: dossier, docs, blessing, onboarding, tasks."""
    onboarding = conn.execute(
        "SELECT status FROM jobs WHERE racket_id = ? AND title LIKE 'Onboarding:%'",
        (racket.id,),
    ).fetchone()
    tasks = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE racket_id = ? AND title NOT LIKE 'Onboarding:%'",
        (racket.id,),
    ).fetchone()[0]
    return [
        {
            "done": racket.dossier_path.is_dir(),
            "title": "Dossier folder created",
            "hint": "raw/ for your documents, wiki/ for the knowledge base",
        },
        {
            "done": raw_count > 0,
            "title": "Business and context documents added",
            "hint": "optional — drop specs, briefs, notes into raw/",
        },
        {
            "done": bool(racket.blessed),
            "title": "Blessed",
            "hint": "agents only work on blessed rackets",
        },
        {
            "done": bool(onboarding and onboarding["status"] in ("done", "in_review"))
            or page_count > 2,
            "title": "Knowledge base built",
            "hint": f"onboarding: {onboarding['status'] if onboarding else 'starts when blessed'}"
            f" · {page_count} wiki pages",
        },
        {"done": tasks > 0, "title": "First task added", "hint": f"{tasks} tasks"},
    ]


def shell(conn: sqlite3.Connection) -> dict[str, Any]:
    """What every page's sidebar and top bar show: rackets with live badges, family state."""
    counts: dict[str, dict[str, int]] = {}
    for sql, key in (
        (
            "SELECT racket_id, COUNT(*) FROM sitdowns WHERE status='open' GROUP BY racket_id",
            "sitdowns",
        ),
        (
            "SELECT racket_id, COUNT(*) FROM hits WHERE status='running' GROUP BY racket_id",
            "running",
        ),
        (
            "SELECT racket_id, COUNT(*) FROM jobs WHERE status='in_review' GROUP BY racket_id",
            "review",
        ),
        (
            "SELECT racket_id, COUNT(*) FROM jobs WHERE status IN ('blocked','failed') "
            "GROUP BY racket_id",
            "blocked",
        ),
    ):
        for racket_id, n in conn.execute(sql):
            counts.setdefault(racket_id or "", {})[key] = n
    rackets = []
    for r in rackets_repo.list_all(conn):
        live = counts.get(r.id, {})
        if r.status == "paused":  # D-033: only what's still running, no asks
            live = {k: v for k, v in live.items() if k == "running"}
        rackets.append(
            {
                "id": r.id,
                "name": r.name,
                "priority": r.priority,
                "status": r.status,
                "blessed": r.blessed,
                **live,
            }
        )
    rackets.sort(key=lambda r: (r["status"] == "archived", r["priority"], r["name"].lower()))
    usage = state.get_json(conn, "bank_usage") or {}
    seven = (usage.get("seven_day") or {}).get("utilization") if isinstance(usage, dict) else None
    return {
        "rackets": rackets,
        "family": family_view(conn),
        "bank_util": seven if isinstance(seven, int | float) else None,
        "bank_detail": state.get_json(conn, "bank_detail") or {},
        "review_total": sum(r.get("review", 0) for r in rackets),
        "sitdown_total": sum(r.get("sitdowns", 0) for r in rackets),
    }


_EVENT_WORDS = {
    "job_added": "Added",
    "job_created": "Created by the Consigliere",
    "capo_sent": "Sent to a Capo",
    "capo_finished": "Capo finished",
    "vetting_report": "Vetted",
    "pr_opened": "Opened for review",
    "job_blocked": "Blocked",
    "job_dropped": "Dropped by the Consigliere",
    "job_deleted": "Deleted",
    "job_sent_back": "Sent back by Don",
    "sitdown_called": "Asked you",
    "sitdown_answered": "You answered",
    "sitdown_dismissed": "You dismissed a question",
    "local_review_merged": "Merged",
    "pr_merged": "Merged",
    "pr_rejected": "Changes requested",
}


def job_detail(conn: sqlite3.Connection, racket_id: str, job_id: str) -> dict[str, Any] | None:
    """Everything the task pop-up shows (D-040): the job, why it needs Don, its questions,
    its runs (live log of the newest) and a timeline."""
    job = conn.execute(
        "SELECT * FROM jobs WHERE id = ? AND racket_id = ?", (job_id, racket_id)
    ).fetchone()
    if job is None:
        return None
    blocked = conn.execute(
        "SELECT summary, created_at FROM kickups WHERE racket_id = ? AND kind = 'blocked' "
        "AND (json_extract(metrics, '$.job_id') = ? OR summary LIKE ? ESCAPE '\\') "
        "ORDER BY created_at DESC LIMIT 1",
        (racket_id, job_id, _like_prefix(job["title"]) + ": %"),
    ).fetchone()
    reason = None
    if blocked is not None and job["status"] in ("blocked", "failed"):
        reason = str(blocked["summary"]).removeprefix(f"{job['title']}: ")
    sitdowns = [
        {**dict(r), "options": _options(r["options"])}
        for r in conn.execute(
            "SELECT id, question, context, options, status, answer, created_at, answered_at "
            "FROM sitdowns WHERE job_id = ? ORDER BY created_at",
            (job_id,),
        )
    ]
    hits = [
        dict(r)
        for r in conn.execute(
            "SELECT id, role, crew, model, status, started_at, ended_at, exit_reason FROM hits "
            "WHERE job_id = ? ORDER BY started_at DESC LIMIT 10",
            (job_id,),
        )
    ]
    timeline = [
        {
            "at": r["ts"],
            "what": _EVENT_WORDS.get(r["action"], r["action"].replace("_", " ")),
            "who": r["actor"],
        }
        for r in conn.execute(
            "SELECT ts, actor, action FROM ledger WHERE job_id = ? AND action NOT LIKE 'tool:%' "
            "ORDER BY id DESC LIMIT 40",
            (job_id,),
        )
    ]
    return {
        "job": dict(job),
        "deps": [dict(r) for r in chains.deps(conn, job_id)],
        "dependents": [dict(r) for r in chains.dependents(conn, job_id)],
        "children": [dict(r) for r in chains.children(conn, job_id)],
        "parent": dict(p)
        if job["parent_id"]
        and (
            p := conn.execute(
                "SELECT id, seq, title, status FROM jobs WHERE id = ?", (job["parent_id"],)
            ).fetchone()
        )
        else None,
        "waits": chains.why_not_start(conn, job_id),
        "feedback": state.get(conn, f"pr_feedback:{job_id}") if job["status"] != "done" else None,
        "note": state.get(conn, f"don_note:{job_id}") if job["status"] != "done" else None,
        "reason": reason,
        "open_sitdowns": [s for s in sitdowns if s["status"] == "open"],
        "history": [s for s in sitdowns if s["status"] == "answered"],
        "hits": hits,
        "live_hit": next((h for h in hits if h["status"] in ("running", "queued")), None),
        "timeline": timeline,
        "live": job["status"] in ("in_progress", "vetting")
        or any(h["status"] in ("running", "queued") for h in hits),
    }


def _like_prefix(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def open_jobs_for_picker(conn: sqlite3.Connection, racket_id: str) -> list[dict[str, Any]]:
    """Unfinished tasks a new task can depend on, newest first."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, seq, title FROM jobs WHERE racket_id = ? AND status NOT IN "
            f"('done', 'cancelled') AND title NOT LIKE '{ONBOARDING_LIKE}' ORDER BY seq DESC",
            (racket_id,),
        )
    ]
