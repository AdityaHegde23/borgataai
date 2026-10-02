"""P1 rules (docs/PROJECT.md §8.6). Only this code decides whether a P1 fires.

Pure and deterministic: `evaluate` reads the database (and the data volume's free space)
and returns alerts; it never sends, writes or calls a model. The engine loop sends each
alert over the Wire, then calls `mark_evaluated`. The Underboss agent may later re-word
an alert's text; the template here is what goes out if it doesn't.

Texts are short and plain: racket and job ids, counts and times only. Never a sit-down
question, a job description, a ledger detail or anything a secret could hide in.

Dedupe keys are stable per (rule, subject), so the sender suppresses repeats within its
window. The heartbeat-stale rule belongs to the Lookout (`borgata.lookout`), not here.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from borgata.config import P1Config

P1Rule = Literal[
    "db", "sitdown", "critical_job", "forbidden_action", "omerta", "bank_closed", "deadline"
]

LAST_EVAL_KEY = "p1_last_eval"
FORBIDDEN_ACTIONS = ("forbidden_action", "guard_violation")
OMERTA_ACTION = "omerta_finding"
# Jobs still waiting on work (not done, cancelled or given up on).
OPEN_STATUSES = ("backlog", "ready", "in_progress", "vetting", "in_review", "blocked", "sitdown")
_GB = 1024**3


@dataclass(frozen=True)
class P1Alert:
    rule: P1Rule
    dedupe_key: str
    racket_id: str | None
    text: str  # template wording; plain, short, no secrets, no sit-down details
    wake: bool  # the "wake me" subset (DB, Omertà; the Lookout too) may also ring


def evaluate(
    conn: sqlite3.Connection,
    now: datetime,
    cfg: P1Config,
    *,
    db_path: Path | None = None,
) -> list[P1Alert]:
    """Every P1 that should fire now. `db_path` defaults to the connection's main file."""
    now = _utc(now)
    path = db_path if db_path is not None else _main_db_path(conn)
    alerts = _db_health(path, cfg)
    try:
        since = _since(conn, now, cfg)
        alerts += _sitdowns(conn, now, cfg)
        alerts += _critical_jobs(conn)
        alerts += _forbidden(conn, since, now, cfg)
        alerts += _omerta(conn, since, now)
        alerts += _bank_closed(conn)
        alerts += _deadlines(conn, now, cfg)
    except sqlite3.Error as exc:
        alerts.append(
            P1Alert(
                "db",
                "p1:db:unreadable",
                None,
                f"Borgata P1: the database can't be read ({type(exc).__name__}).",
                wake=True,
            )
        )
    return alerts


def mark_evaluated(conn: sqlite3.Connection, now: datetime) -> None:
    """Move the 'since last evaluation' cursor. Bookkeeping, like the heartbeat: no ledger row."""
    conn.execute(
        "INSERT INTO family (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (LAST_EVAL_KEY, iso(now)),
    )


def iso(moment: datetime) -> str:
    """The ledger's timestamp format (borgata.clock.now_iso) for an arbitrary moment."""
    return _utc(moment).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# --- rules -------------------------------------------------------------------------------


def _db_health(path: Path | None, cfg: P1Config) -> list[P1Alert]:
    if path is None:  # in-memory database: nothing on disk to check
        return []
    out: list[P1Alert] = []
    writable = [p for p in (path, path.with_name(path.name + "-wal")) if p.exists()]
    if not all(os.access(p, os.W_OK) for p in [*writable, path.parent]):
        out.append(
            P1Alert(
                "db",
                "p1:db:unwritable",
                None,
                "Borgata P1: the database is not writable. The family is stalled.",
                wake=True,
            )
        )
    try:
        usage = shutil.disk_usage(path.parent)
    except OSError:
        return out
    free_pct = 100.0 * usage.free / usage.total if usage.total else 0.0
    if free_pct < cfg.disk_min_free_pct or usage.free < cfg.disk_min_free_gb * _GB:
        out.append(
            P1Alert(
                "db",
                "p1:db:disk",
                None,
                f"Borgata P1: disk nearly full ({usage.free / _GB:.1f} GB, "
                f"{free_pct:.0f}% free on the data volume).",
                wake=True,
            )
        )
    return out


def _sitdowns(conn: sqlite3.Connection, now: datetime, cfg: P1Config) -> list[P1Alert]:
    # Only id, racket, age: never the question, options or context.
    rows = conn.execute(
        "SELECT s.id, s.racket_id, s.created_at FROM sitdowns s "
        "JOIN rackets r ON r.id = s.racket_id "
        f"WHERE s.status = 'open' AND {_P1_RACKET} ORDER BY s.created_at"
    ).fetchall()
    out: list[P1Alert] = []
    for row in rows:
        hours = (now - _parse(row["created_at"])).total_seconds() / 3600
        if hours > cfg.sitdown_open_hours:
            out.append(
                P1Alert(
                    "sitdown",
                    f"p1:sitdown:{row['id']}",
                    row["racket_id"],
                    f"Borgata P1: a sit-down on P1 racket {row['racket_id']} has waited "
                    f"{hours:.0f} h. Answer it on the Books.",
                    wake=False,
                )
            )
    return out


def _critical_jobs(conn: sqlite3.Connection) -> list[P1Alert]:
    rows = conn.execute(
        "SELECT j.id, j.racket_id, j.status FROM jobs j JOIN rackets r ON r.id = j.racket_id "
        "WHERE j.critical = 1 AND j.status IN ('failed', 'blocked') AND j.crew_used = 'claude' "
        "AND r.status != 'paused' ORDER BY j.id"
    ).fetchall()
    return [
        P1Alert(
            "critical_job",
            f"p1:critical_job:{row['id']}",
            row["racket_id"],
            f"Borgata P1: critical job {row['id']} on {row['racket_id']} is {row['status']} "
            "after a Claude-crew attempt.",
            wake=False,
        )
        for row in rows
    ]


def _forbidden(conn: sqlite3.Connection, since: str, now: datetime, cfg: P1Config) -> list[P1Alert]:
    counts = _ledger_counts(conn, FORBIDDEN_ACTIONS, since, now)
    rows = conn.execute(
        "SELECT racket_id, result FROM hits "
        "WHERE result IS NOT NULL AND ended_at > ? AND ended_at <= ?",
        (since, iso(now)),
    ).fetchall()
    for row in rows:
        if _denials(row["result"]) >= cfg.denials_min:
            counts[row["racket_id"]] += 1
    return [
        P1Alert(
            "forbidden_action",
            f"p1:forbidden_action:{racket or 'family'}",
            racket,
            f"Borgata P1: forbidden action attempted {n}x on {racket or 'the family'}. "
            "See the ledger on the Books.",
            wake=False,
        )
        for racket, n in sorted(counts.items(), key=lambda kv: kv[0] or "")
    ]


def _omerta(conn: sqlite3.Connection, since: str, now: datetime) -> list[P1Alert]:
    counts = _ledger_counts(conn, (OMERTA_ACTION,), since, now)
    return [
        P1Alert(
            "omerta",
            f"p1:omerta:{racket or 'family'}",
            racket,
            f"Borgata P1: Omertà found a possible secret ({n}x) on {racket or 'the family'}. "
            "Check the Books.",
            wake=True,
        )
        for racket, n in sorted(counts.items(), key=lambda kv: kv[0] or "")
    ]


def _bank_closed(conn: sqlite3.Connection) -> list[P1Alert]:
    if _family(conn, "bank") != "closed":
        return []
    rackets = [
        row["id"]
        for row in conn.execute(
            f"SELECT r.id FROM rackets r WHERE {_P1_RACKET} AND EXISTS "
            f"(SELECT 1 FROM jobs j WHERE j.racket_id = r.id AND j.status IN {_OPEN}) "
            "ORDER BY r.id"
        )
    ]
    if not rackets:
        return []
    return [
        P1Alert(
            "bank_closed",
            "p1:bank_closed",
            None,
            f"Borgata P1: the Bank is closed with P1 work pending ({', '.join(rackets)}). "
            "Local crew only until it reopens.",
            wake=False,
        )
    ]


def _deadlines(conn: sqlite3.Connection, now: datetime, cfg: P1Config) -> list[P1Alert]:
    rows = conn.execute(
        "SELECT r.id, r.deadline, COUNT(j.id) AS open_jobs FROM rackets r "
        f"JOIN jobs j ON j.racket_id = r.id AND j.status IN {_OPEN} "
        f"WHERE {_P1_RACKET} AND r.deadline IS NOT NULL GROUP BY r.id ORDER BY r.id"
    ).fetchall()
    out: list[P1Alert] = []
    for row in rows:
        deadline = _parse_deadline(row["deadline"])
        if deadline is None:
            continue
        hours = (deadline - now).total_seconds() / 3600
        key = f"p1:deadline:{row['id']}:{now.date().isoformat()}"
        if hours >= cfg.deadline_hours or _sent_before(conn, key):
            continue  # once a day: the key carries the date
        when = f"in {hours:.0f} h" if hours >= 0 else f"passed {-hours:.0f} h ago"
        out.append(
            P1Alert(
                "deadline",
                key,
                row["id"],
                f"Borgata P1: deadline for P1 racket {row['id']} {when} "
                f"with {row['open_jobs']} open jobs.",
                wake=False,
            )
        )
    return out


# --- helpers -----------------------------------------------------------------------------

# Paused rackets are silent (D-033): Don paused them and hears nothing more about them.
# Security and infrastructure alerts (Omertà, forbidden actions, the database) still fire.
_P1_RACKET = "r.priority = 'P1' AND r.blessed = 1 AND r.status NOT IN ('archived', 'paused')"
_OPEN = "(" + ", ".join(f"'{s}'" for s in OPEN_STATUSES) + ")"


def _since(conn: sqlite3.Connection, now: datetime, cfg: P1Config) -> str:
    """Start of the ledger window: the last evaluation minus a grace period.

    The grace re-scans rows whose timestamp was taken before a slow commit; the overlap is
    harmless because the per-racket dedupe keys make the sender suppress the repeat.
    """
    last = _family(conn, LAST_EVAL_KEY)
    start = _parse(last) if last else now
    return iso(start - timedelta(seconds=cfg.ledger_grace_s))


def _ledger_counts(
    conn: sqlite3.Connection, actions: tuple[str, ...], since: str, now: datetime
) -> Counter[str | None]:
    marks = ", ".join("?" for _ in actions)
    rows = conn.execute(
        f"SELECT racket_id, COUNT(*) AS n FROM ledger WHERE action IN ({marks}) "
        "AND ts > ? AND ts <= ? GROUP BY racket_id",
        (*actions, since, iso(now)),
    ).fetchall()
    return Counter({row["racket_id"]: row["n"] for row in rows})


def _denials(result: str) -> int:
    """Denials that hit the deny list (D-044); older hits only carry the raw list."""
    try:
        data = json.loads(result)
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    forbidden = data.get("forbidden_denials")
    if isinstance(forbidden, int):
        return forbidden
    denials = data.get("permission_denials")
    return len(denials) if isinstance(denials, list) else 0


def _sent_before(conn: sqlite3.Connection, dedupe_key: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM wires WHERE dedupe_key = ? AND status = 'sent' LIMIT 1", (dedupe_key,)
    ).fetchone()
    return row is not None


def _family(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM family WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _main_db_path(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return Path(row[2]) if row[2] else None
    return None


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _parse(text: str) -> datetime:
    return _utc(datetime.fromisoformat(text))


def _parse_deadline(text: str) -> datetime | None:
    """A date-only deadline (the manifest's form) means the end of that day, UTC."""
    try:
        if len(text) == 10:
            return datetime.combine(date.fromisoformat(text), time.max, tzinfo=UTC)
        return _parse(text)
    except ValueError:
        return None
