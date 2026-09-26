"""Escalation (§10): how many times a job has failed on each crew, and what that allows.

Deterministic. A failure is a Capo hit that didn't succeed, or succeeded but failed vetting.
Counting restarts after Don answers a sit-down for the job (his answer is new information).

- local failures ≥ `capo_retries_local` → the crew floor becomes Claude, if the racket allows
  escalation; otherwise the job is exhausted.
- Claude failures ≥ 2 → exhausted: the job is blocked and a sit-down is raised for Don
  (a P1 if the job is critical — the P1 rules see a critical job blocked after Claude).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal

from borgata.models import Job, Racket
from borgata.plugins.protocols import Trade

CLAUDE_TRIES = 2

Verdict = Literal["any", "claude", "exhausted"]


@dataclass(frozen=True)
class Attempts:
    local_failed: int
    claude_failed: int


def attempts(conn: sqlite3.Connection, job_id: str) -> Attempts:
    since = conn.execute(
        "SELECT MAX(answered_at) FROM sitdowns WHERE job_id = ? AND status = 'answered'",
        (job_id,),
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT crew, status, result, ended_at FROM hits WHERE job_id = ? AND role = 'capo' "
        "AND ended_at IS NOT NULL",
        (job_id,),
    ).fetchall()
    local = claude = 0
    for row in rows:
        if since and row["ended_at"] <= since:
            continue
        if not _failed(row["status"], row["result"]):
            continue
        if row["crew"] == "claude":
            claude += 1
        else:
            local += 1
    return Attempts(local, claude)


def _failed(status: str, raw: str | None) -> bool:
    if status in ("killed",):  # lost to a reboot or lay low: not the Capo's fault
        return False
    if status != "succeeded":
        return True
    vetting = (json.loads(raw) if raw else {}).get("vetting")
    return bool(vetting) and not vetting.get("passed")


def verdict(att: Attempts, racket: Racket, retries_local: int) -> Verdict:
    if att.claude_failed >= CLAUDE_TRIES:
        return "exhausted"
    if att.local_failed >= retries_local:
        return "claude" if racket.allow_escalation else "exhausted"
    return "any"


def retries_local(racket: Racket, family_default: int) -> int:
    value = racket.settings.get("limits", {}).get("capo_retries_local")
    return int(value) if value is not None else family_default


def effective_floor(
    conn: sqlite3.Connection, racket: Racket, job: Job, trade: Trade, family_retries: int
) -> tuple[str, Verdict]:
    """(floor, verdict) for the job's next hit, escalation included."""
    from borgata.capo import crew_floor

    v = verdict(attempts(conn, job.id), racket, retries_local(racket, family_retries))
    return crew_floor.floor(racket, job, trade, escalated=v == "claude"), v
