"""The Morning Word (§8.8): a deterministic template, used as the agent's starting point and
as the fallback when the model is down."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from borgata import bank
from borgata.db import rackets as rackets_repo

MORNING_KEY = "morning_word"


def template(conn: sqlite3.Connection, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    since = (now - timedelta(hours=24)).isoformat().replace("+00:00", "Z")
    lines = [f"Morning Word — {now.date().isoformat()}", ""]
    waiting = conn.execute(
        "SELECT r.name, COUNT(*) AS n FROM jobs j JOIN rackets r ON r.id = j.racket_id "
        "WHERE j.status = 'in_review' AND r.status != 'paused' GROUP BY r.id ORDER BY r.priority"
    ).fetchall()
    if waiting:
        total = sum(w["n"] for w in waiting)
        lines.append(
            f"Waiting for your review: {total} ({', '.join(f'{w[0]} {w[1]}' for w in waiting)})"
        )
        lines.append("")
    paused: list[str] = []
    for r in rackets_repo.list_all(conn):
        if r.status == "archived" or not r.blessed:
            continue
        if r.status == "paused":  # D-033: named once, nothing more
            paused.append(r.name)
            continue
        done = _count(
            conn, "SELECT COUNT(*) FROM jobs WHERE racket_id=? AND done_at >= ?", r.id, since
        )
        working = _count(
            conn,
            "SELECT COUNT(*) FROM jobs WHERE racket_id=? AND status IN "
            "('in_progress','vetting','in_review')",
            r.id,
        )
        sitdowns = _count(
            conn, "SELECT COUNT(*) FROM sitdowns WHERE racket_id=? AND status='open'", r.id
        )
        risks = _count(
            conn,
            "SELECT COUNT(*) FROM kickups WHERE racket_id=? AND kind IN "
            "('risk','blocked') AND created_at >= ?",
            r.id,
            since,
        )
        line = f"- {r.name} ({r.priority}): {done} done, {working} in progress"
        if sitdowns:
            line += f", {sitdowns} sit-down{'s' if sitdowns > 1 else ''} waiting"
        if risks:
            line += f", {risks} risk{'s' if risks > 1 else ''}"
        lines.append(line)
    if len(lines) == 2:
        lines.append("- No active rackets." if paused else "- No blessed rackets yet.")
    if paused:
        lines += ["", f"Paused: {', '.join(paused)}."]
    s = bank.state(conn)
    util = "" if s.seven_day is None else f", weekly use {s.seven_day:.0%}"
    lines += ["", f"Bank: {'open' if s.open else 'closed'}{util}."]
    return "\n".join(lines)


def written_today(conn: sqlite3.Connection, today: str) -> bool:
    from borgata.db import family

    word = family.get_json(conn, MORNING_KEY) or {}
    return str(word.get("at", "")).startswith(today)


def _count(conn: sqlite3.Connection, sql: str, *args: object) -> int:
    return int(conn.execute(sql, args).fetchone()[0])
