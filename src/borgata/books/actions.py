"""Don's actions on the Books: row updates, a ledger row and a whisper, in one transaction.

The Books never run hits or agents. They record what Don decided and whisper it; the
Underboss engine acts on the whispers (kills hits, resumes Consigliere threads, ...).
Whisper types and payloads written here:

    flag_changed       racket   {"fields": [...]}  (pause/resume add "status")
    job_added          racket, job
    sitdown_answered   racket, job?  {"sitdown": id}
    kill_hit           racket?, job?  {"hit": id}
    lay_low            {"on": bool, "now": bool}
    bank_changed       {"state": "open" | "closed"}
    raw_added          racket   {"file": name}
    wiki_edited        racket   {"page": name}
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import structlog

from borgata import branches, gitident
from borgata.books import state
from borgata.clock import now_iso
from borgata.config import Settings
from borgata.db import chains, family, ledger, whispers
from borgata.db import jobs as jobs_repo
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.models import Job, Racket
from borgata.recruiter import onboarding_job

ACTOR = "don"
PRIORITIES = ("P1", "P2", "P3", "P4")
CREWS = ("local", "claude")
_ASSOCIATE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
TITLE_MAX = 200
TEXT_MAX = 20_000

log = structlog.get_logger(__name__)


class BooksError(Exception):
    """Don asked for something that can't be done; the message says why."""


class NotFoundError(BooksError):
    """The racket, sit-down or hit doesn't exist."""


@dataclass(frozen=True)
class Flags:
    blessed: bool
    priority: str
    crew: str
    consigliere_crew: str
    allow_escalation: bool
    deadline: str | None
    associates: tuple[str, ...]
    author_name: str | None = None  # commit identity for client repos (D-025)
    author_email: str | None = None
    front: str | None = None  # None: unchanged. "local" keeps work on this machine (D-035)
    work_branch: str | None = None  # where task work merges (D-042); None: the base branch
    auto_merge: bool | None = None  # None: unchanged; False: "Wait for me to merge" (default)


def parse_flags(
    *,
    blessed: bool,
    priority: str,
    crew: str,
    consigliere_crew: str,
    allow_escalation: bool,
    deadline: str,
    associates: str,
    author_name: str = "",
    author_email: str = "",
    front: str = "",
    fronts: tuple[str, ...] = (),
    work_branch: str = "",
    wait_for_me: bool | None = None,
) -> Flags:
    """Validate the flags form. Associates come as a comma-separated list; `fronts` are
    the registered fronts a racket may switch to."""
    front = front.strip()
    if front and front not in fronts:
        raise BooksError(f"front must be one of {', '.join(fronts) or 'the registered fronts'}")
    if priority not in PRIORITIES:
        raise BooksError(f"priority must be one of {', '.join(PRIORITIES)}")
    if crew not in CREWS or consigliere_crew not in CREWS:
        raise BooksError("crew must be local or claude")
    deadline = deadline.strip()
    if deadline:
        try:
            deadline = date.fromisoformat(deadline).isoformat()
        except ValueError as exc:
            raise BooksError(f"deadline must be a date (YYYY-MM-DD), got {deadline!r}") from exc
    names = tuple(dict.fromkeys(a.strip() for a in associates.split(",") if a.strip()))
    bad = [a for a in names if not _ASSOCIATE.match(a)]
    if bad:
        raise BooksError(f"bad associate names: {', '.join(bad)}")
    author_name, author_email = author_name.strip(), author_email.strip()
    if bool(author_name) != bool(author_email):
        raise BooksError("set both the git author name and email, or neither")
    if author_name and not gitident.valid_name(author_name):
        raise BooksError("the git author name must be one line without < or >")
    if author_email and not gitident.valid_email(author_email):
        raise BooksError(f"{author_email!r} isn't an email address")
    work_branch = work_branch.strip()
    if work_branch and not branches.valid(work_branch):
        raise BooksError(f"{work_branch!r} isn't a valid branch name")
    if wait_for_me is False and not work_branch:
        raise BooksError(
            "automatic merging needs a work branch (e.g. dev): Borgata never merges into "
            "your base branch, main or master by itself"
        )
    return Flags(
        work_branch=work_branch or None,
        auto_merge=None if wait_for_me is None else not wait_for_me,
        front=front or None,
        author_name=author_name or None,
        author_email=author_email or None,
        blessed=blessed,
        priority=priority,
        crew=crew,
        consigliere_crew=consigliere_crew,
        allow_escalation=allow_escalation,
        deadline=deadline or None,
        associates=names,
    )


def set_flags(conn: sqlite3.Connection, racket_id: str, flags: Flags) -> list[str]:
    """Apply the flags form. Returns the changed fields (nothing is written if none)."""
    with transaction(conn):
        racket = _live_racket(conn, racket_id)
        changes = _flag_changes(racket, flags)
        if not changes:
            return []
        conn.execute(
            """
            UPDATE rackets SET blessed = ?, priority = ?, crew = ?, consigliere_crew = ?,
              allow_escalation = ?, deadline = ?, associates = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                int(flags.blessed),
                flags.priority,
                flags.crew,
                flags.consigliere_crew,
                int(flags.allow_escalation),
                flags.deadline,
                _json_list(flags.associates),
                now_iso(),
                racket_id,
            ),
        )
        if flags.auto_merge and flags.work_branch in branches.protected(racket):
            raise BooksError(
                f"{flags.work_branch!r} is protected: pick a separate work branch (e.g. dev)"
            )
        if "front" in changes:
            if flags.front != "local" and not _has_origin(racket.racket_path):
                raise BooksError(
                    f"{racket.name} has no origin remote to push to: add one "
                    "(git remote add origin …) before switching from local"
                )
            conn.execute("UPDATE rackets SET front = ? WHERE id = ?", (flags.front, racket_id))
        if changes.keys() & {"author_name", "author_email", "work_branch", "auto_merge"}:
            settings = dict(racket.settings)
            git = dict(settings.get("git") or {})
            if flags.auto_merge is not None:
                git["auto_merge"] = flags.auto_merge
            for key in ("author_name", "author_email", "work_branch"):
                value = getattr(flags, key)
                if value:
                    git[key] = value
                else:
                    git.pop(key, None)
            settings["git"] = git
            conn.execute(
                "UPDATE rackets SET settings = ? WHERE id = ?",
                (json.dumps(settings, sort_keys=True), racket_id),
            )
        ledger.write(conn, ACTOR, "flags_changed", racket_id=racket_id, detail=changes)
        if "blessed" in changes:
            action = "racket_blessed" if flags.blessed else "racket_unblessed"
            ledger.write(conn, ACTOR, action, racket_id=racket_id)
            if flags.blessed:
                onboarding_job(conn, racket_id)  # the Consigliere's first job (§8.7)
        fields = sorted(changes)
        whispers.add(conn, "flag_changed", racket_id=racket_id, payload={"fields": fields})
    log.info("books_flags_changed", racket=racket_id, fields=fields)
    return fields


def _flag_changes(racket: Racket, flags: Flags) -> dict[str, Any]:
    current = {
        "blessed": racket.blessed,
        "priority": racket.priority,
        "crew": racket.crew,
        "consigliere_crew": racket.consigliere_crew,
        "allow_escalation": racket.allow_escalation,
        "deadline": racket.deadline,
        "associates": list(racket.associates),
        "author_name": (racket.settings.get("git") or {}).get("author_name"),
        "author_email": (racket.settings.get("git") or {}).get("author_email"),
        "work_branch": (racket.settings.get("git") or {}).get("work_branch"),
        "auto_merge": bool((racket.settings.get("git") or {}).get("auto_merge")),
    }
    if flags.auto_merge is None:
        current.pop("auto_merge")
    if flags.front is not None:
        current["front"] = racket.front
    wanted = {**flags.__dict__, "associates": list(flags.associates)}
    return {k: [current[k], wanted[k]] for k in current if current[k] != wanted[k]}


def _has_origin(repo: Path) -> bool:
    out = subprocess.run(
        ["git", "-C", str(repo), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return out.returncode == 0 and bool(out.stdout.strip())


def _json_list(values: tuple[str, ...]) -> str:
    return json.dumps(list(values))


def set_paused(conn: sqlite3.Connection, racket_id: str, paused: bool) -> None:
    """Pause (active -> paused) or resume (paused -> active) a racket."""
    want, frm = ("paused", "active") if paused else ("active", "paused")
    with transaction(conn):
        racket = _live_racket(conn, racket_id)
        if racket.status != frm:
            raise BooksError(f"racket {racket_id!r} is {racket.status}, not {frm}")
        rackets_repo.set_status(conn, racket_id, want)
        ledger.write(
            conn, ACTOR, "racket_paused" if paused else "racket_resumed", racket_id=racket_id
        )
        whispers.add(
            conn,
            "flag_changed",
            racket_id=racket_id,
            payload={"fields": ["status"], "status": want},
        )


def add_job(
    conn: sqlite3.Connection,
    racket_id: str,
    *,
    title: str,
    description: str,
    priority: int,
    critical: bool,
    target_branch: str = "",
    depends_on: list[str] | None = None,
) -> Job:
    title = title.strip()
    target_branch = target_branch.strip()
    if target_branch and not branches.valid(target_branch):
        raise BooksError(f"{target_branch!r} isn't a valid branch name")
    if not title or len(title) > TITLE_MAX:
        raise BooksError(f"a job needs a title of at most {TITLE_MAX} characters")
    if not 1 <= priority <= 5:
        raise BooksError("job priority must be 1 (highest) to 5")
    if len(description) > TEXT_MAX:
        raise BooksError(f"description is longer than {TEXT_MAX} characters")
    with transaction(conn):
        _live_racket(conn, racket_id)
        job = jobs_repo.create(
            conn,
            racket_id,
            title,
            description=description.strip() or None,
            source="don",
            priority=priority,
            critical=critical,
            target_branch=target_branch or None,
        )
        try:
            chains.add_deps(conn, job.id, racket_id, [d for d in depends_on or [] if d])
        except chains.ChainError as exc:
            raise BooksError(str(exc)) from exc
        ledger.write(conn, ACTOR, "job_added", racket_id=racket_id, job_id=job.id)
        whispers.add(conn, "job_added", racket_id=racket_id, job_id=job.id)
    return job


def answer_sitdown(conn: sqlite3.Connection, racket_id: str, sitdown_id: str, answer: str) -> None:
    """Record Don's answer. The ledger and whisper carry only the id, never the details."""
    answer = answer.strip()
    if not answer or len(answer) > TEXT_MAX:
        raise BooksError(f"an answer must be 1 to {TEXT_MAX} characters")
    with transaction(conn):
        row = conn.execute(
            "SELECT job_id FROM sitdowns WHERE id = ? AND racket_id = ? AND status = 'open'",
            (sitdown_id, racket_id),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"no open sit-down {sitdown_id!r} for racket {racket_id!r}")
        conn.execute(
            "UPDATE sitdowns SET answer = ?, answered_at = ?, status = 'answered' WHERE id = ?",
            (answer, now_iso(), sitdown_id),
        )
        detail = {"sitdown": sitdown_id}
        job_id = row["job_id"]
        ledger.write(
            conn, ACTOR, "sitdown_answered", racket_id=racket_id, job_id=job_id, detail=detail
        )
        whispers.add(conn, "sitdown_answered", racket_id=racket_id, job_id=job_id, payload=detail)


def dismiss_sitdown(conn: sqlite3.Connection, racket_id: str, sitdown_id: str) -> None:
    """Don waves a question away without answering (D-039). A tick waiting on it resumes,
    and the Consigliere is told once not to ask it again."""
    with transaction(conn):
        row = conn.execute(
            "SELECT job_id FROM sitdowns WHERE id = ? AND racket_id = ? AND status = 'open'",
            (sitdown_id, racket_id),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"no open sit-down {sitdown_id!r} for racket {racket_id!r}")
        conn.execute(
            "UPDATE sitdowns SET status = 'cancelled', answered_at = ? WHERE id = ?",
            (now_iso(), sitdown_id),
        )
        detail = {"sitdown": sitdown_id}
        job_id = row["job_id"]
        ledger.write(
            conn, ACTOR, "sitdown_dismissed", racket_id=racket_id, job_id=job_id, detail=detail
        )
        whispers.add(conn, "sitdown_dismissed", racket_id=racket_id, job_id=job_id, payload=detail)


def kill_hit(conn: sqlite3.Connection, hit_id: str) -> None:
    """Ask the engine to kill a running or queued hit."""
    with transaction(conn):
        row = conn.execute(
            "SELECT racket_id, job_id, status FROM hits WHERE id = ?", (hit_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"no hit {hit_id!r}")
        if row["status"] not in ("running", "queued"):
            raise BooksError(f"hit {hit_id!r} is {row['status']}")
        ids = {"racket_id": row["racket_id"], "job_id": row["job_id"]}
        ledger.write(conn, ACTOR, "kill_requested", **ids, detail={"hit": hit_id})
        whispers.add(conn, "kill_hit", **ids, payload={"hit": hit_id})


def set_lying_low(conn: sqlite3.Connection, on: bool, *, now: bool = False) -> None:
    """Global pause. `now` (only with on) also asks the engine to kill running hits."""
    payload = {"on": on, "now": on and now}
    with transaction(conn):
        state.put(conn, state.LYING_LOW, "1" if on else "0")
        ledger.write(conn, ACTOR, "lay_low", detail=payload)
        whispers.add(conn, "lay_low", payload=payload)


def set_bank(conn: sqlite3.Connection, open_: bool) -> None:
    """Flip the Bank switch (D-004): closed means Claude-crew hits are off."""
    value = "open" if open_ else "closed"
    with transaction(conn):
        state.put(conn, state.BANK, value)
        # Don's close carries no reopen time, so the engine never reopens it on its own.
        if open_:
            family.delete(conn, "bank_detail")
        else:
            family.put_json(conn, "bank_detail", {"by": "don", "reason": "closed by Don"})
        ledger.write(conn, ACTOR, "bank_changed", detail={"state": value})
        whispers.add(conn, "bank_changed", payload={"state": value})


def record_raw_added(conn: sqlite3.Connection, racket_id: str, name: str, size: int) -> None:
    with transaction(conn):
        ledger.write(
            conn, ACTOR, "raw_added", racket_id=racket_id, detail={"file": name, "bytes": size}
        )
        whispers.add(conn, "raw_added", racket_id=racket_id, payload={"file": name})


def record_wiki_edited(conn: sqlite3.Connection, racket_id: str, page: str) -> None:
    with transaction(conn):
        ledger.write(conn, ACTOR, "wiki_edited", racket_id=racket_id, detail={"page": page})
        whispers.add(conn, "wiki_edited", racket_id=racket_id, payload={"page": page})


def get_racket(conn: sqlite3.Connection, racket_id: str) -> Racket:
    racket = rackets_repo.get(conn, racket_id)
    if racket is None:
        raise NotFoundError(f"no racket {racket_id!r}")
    return racket


def _live_racket(conn: sqlite3.Connection, racket_id: str) -> Racket:
    racket = get_racket(conn, racket_id)
    if racket.status == "archived":
        raise BooksError(f"racket {racket_id!r} is archived")
    return racket


def answer_family_sitdown(conn: sqlite3.Connection, sitdown_id: str, answer: str) -> None:
    """Don answers a family-level question; the Underboss agent reads it next tick."""
    answer = answer.strip()
    if not answer:
        raise BooksError("the answer is empty")
    with transaction(conn):
        cur = conn.execute(
            "UPDATE family_sitdowns SET status = 'answered', answer = ?, answered_at = ? "
            "WHERE id = ? AND status = 'open'",
            (answer, now_iso(), sitdown_id),
        )
        if cur.rowcount != 1:
            raise BooksError("no open family sit-down with that id")
        ledger.write(conn, ACTOR, "family_sitdown_answered", detail={"id": sitdown_id})
        whispers.add(conn, "family_sitdown_answered", payload={"id": sitdown_id})
        conn.execute(
            "INSERT INTO family (key, value) VALUES ('underboss_wake', 'don_answer') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )


def ask_underboss(conn: sqlite3.Connection, question: str) -> str:
    """Don asks the Underboss something; its next tick (woken now) answers on the home page."""
    question = question.strip()
    if not question:
        raise BooksError("the question is empty")
    if len(question) > 2000:
        raise BooksError("keep the question under 2000 characters")
    import uuid

    qid = "q-" + uuid.uuid4().hex[:10]
    with transaction(conn):
        conn.execute(
            "INSERT INTO questions (id, question, created_at) VALUES (?, ?, ?)",
            (qid, question, now_iso()),
        )
        ledger.write(conn, ACTOR, "question_asked", detail={"id": qid})
        whispers.add(conn, "don_question", payload={"id": qid})
        conn.execute(
            "INSERT INTO family (key, value) VALUES ('underboss_wake', 'question') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
    return qid


def set_audience_muted(conn: sqlite3.Connection, muted: bool) -> None:
    """Close or open Jimmy's mic. Lay low and `borgata stop` close it too."""
    with transaction(conn):
        family.put(conn, "audience_muted", "1" if muted else "0")
        ledger.write(conn, ACTOR, "audience_muted" if muted else "audience_unmuted", detail={})


def start_racket(conn: sqlite3.Connection, racket_id: str) -> None:
    """'Start now' on Add racket: bless it (Don's explicit choice), create the onboarding job
    and wake its Consigliere so it starts learning the racket right away."""
    with transaction(conn):
        conn.execute(
            "UPDATE rackets SET blessed = 1, updated_at = ? WHERE id = ?", (now_iso(), racket_id)
        )
        ledger.write(
            conn, ACTOR, "racket_blessed", racket_id=racket_id, detail={"via": "start now"}
        )
        onboarding_job(conn, racket_id)
        conn.execute(
            "INSERT INTO family (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"consigliere_wake:{racket_id}", now_iso()),
        )


def local_review_decision(
    conn: sqlite3.Connection, racket_id: str, job_id: str, *, merged: bool, feedback: str = ""
) -> None:
    """Record Don's decision on a local review: merged → done; sent back → ready + feedback."""
    job = conn.execute(
        "SELECT * FROM jobs WHERE id = ? AND racket_id = ?", (job_id, racket_id)
    ).fetchone()
    if job is None or job["status"] != "in_review":
        raise BooksError("that job isn't waiting for review")
    with transaction(conn):
        if merged:
            conn.execute(
                "UPDATE jobs SET status='done', done_at=?, updated_at=? WHERE id=?",
                (now_iso(), now_iso(), job_id),
            )
            conn.execute(
                "UPDATE rackets SET last_progress_at = ? WHERE id = ?", (now_iso(), racket_id)
            )
            ledger.write(
                conn,
                ACTOR,
                "pr_merged",
                racket_id=racket_id,
                job_id=job_id,
                detail={"url": job["pr_url"], "by": "don"},
            )
            whispers.add(conn, "pr_merged", racket_id=racket_id, job_id=job_id)
        else:
            if not feedback.strip():
                raise BooksError("say what should change")
            conn.execute(
                "UPDATE jobs SET status='ready', updated_at=? WHERE id=?", (now_iso(), job_id)
            )
            conn.execute(
                "INSERT INTO family (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"pr_feedback:{job_id}", feedback.strip()[:4000]),
            )
            ledger.write(conn, ACTOR, "pr_sent_back", racket_id=racket_id, job_id=job_id)
            whispers.add(conn, "pr_rejected", racket_id=racket_id, job_id=job_id)


def delete_job(conn: sqlite3.Connection, racket_id: str, job_id: str) -> None:
    """Don deletes a task from the board, at any step. The row stays (cancelled, hidden) so
    the ledger and hits keep their history; its running hits are stopped, its open
    sit-downs closed, and nothing can bring it back (migration 010)."""
    with transaction(conn):
        _live_racket(conn, racket_id)
        job = jobs_repo.get(conn, job_id)
        if job is None or job.racket_id != racket_id:
            raise NotFoundError(f"no job {job_id!r} in {racket_id!r}")
        if job.status == "cancelled":
            return
        jobs_repo.set_status(conn, job_id, "cancelled")
        closed = conn.execute(
            "UPDATE sitdowns SET status = 'cancelled', answered_at = ? "
            "WHERE job_id = ? AND status = 'open'",
            (now_iso(), job_id),
        ).rowcount
        hits = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM hits WHERE job_id = ? AND status IN ('running', 'queued')",
                (job_id,),
            )
        ]
        for hit_id in hits:
            whispers.add(
                conn, "kill_hit", racket_id=racket_id, job_id=job_id, payload={"hit": hit_id}
            )
        detail = {"from": job.status, "hits_stopped": len(hits), "sitdowns_closed": closed}
        ledger.write(conn, ACTOR, "job_deleted", racket_id=racket_id, job_id=job_id, detail=detail)
        whispers.add(conn, "job_deleted", racket_id=racket_id, job_id=job_id)
    log.info("books_job_deleted", racket=racket_id, job=job_id, **detail)


def link_job(conn: sqlite3.Connection, racket_id: str, job_id: str, depends_on: str) -> None:
    """Don makes a task wait for another (D-043)."""
    with transaction(conn):
        _live_racket(conn, racket_id)
        job = jobs_repo.get(conn, job_id)
        if job is None or job.racket_id != racket_id:
            raise NotFoundError(f"no job {job_id!r} in {racket_id!r}")
        try:
            added = chains.add_deps(conn, job_id, racket_id, [depends_on])
        except chains.ChainError as exc:
            raise BooksError(str(exc)) from exc
        ledger.write(
            conn,
            ACTOR,
            "job_linked",
            racket_id=racket_id,
            job_id=job_id,
            detail={"depends_on": added},
        )
        whispers.add(conn, "flag_changed", racket_id=racket_id, payload={"fields": ["chain"]})


def send_back_job(conn: sqlite3.Connection, racket_id: str, job_id: str, note: str) -> None:
    """A blocked or failed task goes back to the Consigliere with Don's note (D-040)."""
    note = note.strip()
    if not note or len(note) > TEXT_MAX:
        raise BooksError(f"a note must be 1 to {TEXT_MAX} characters")
    with transaction(conn):
        _live_racket(conn, racket_id)
        job = jobs_repo.get(conn, job_id)
        if job is None or job.racket_id != racket_id:
            raise NotFoundError(f"no job {job_id!r} in {racket_id!r}")
        if job.status not in ("blocked", "failed"):
            raise BooksError(f"only a blocked or failed task can be sent back (it is {job.status})")
        jobs_repo.set_status(conn, job_id, "ready")
        family.put(conn, f"don_note:{job_id}", note)
        ledger.write(conn, ACTOR, "job_sent_back", racket_id=racket_id, job_id=job_id)
        whispers.add(conn, "job_sent_back", racket_id=racket_id, job_id=job_id)


def set_family_settings(
    conn: sqlite3.Connection, *, underboss_crew: str, default_consigliere_crew: str, access: str
) -> None:
    """Family-wide agent settings (D-049); keys are separate (Keychain, `save_api_key`)."""
    from borgata import agent_route

    values = {
        agent_route.UNDERBOSS_CREW: underboss_crew,
        agent_route.DEFAULT_CONSIGLIERE_CREW: default_consigliere_crew,
        agent_route.ACCESS_KEY: access,
    }
    with transaction(conn):
        for key, value in values.items():
            family.put(conn, key, value)
        ledger.write(conn, ACTOR, "family_settings_changed", detail=values)
        whispers.add(conn, "flag_changed", payload={"fields": sorted(values)})


def save_api_key(account: str, value: str, *, remove: bool = False) -> None:
    """Store an Anthropic API key in the Keychain (never the database). Blank keeps the
    current one; `remove` deletes it."""
    from borgata import keys

    value = value.strip()
    if remove:
        keys.delete(account)
        return
    if not value:
        return
    if not value.startswith("sk-") or len(value) < 20 or any(c.isspace() for c in value):
        raise BooksError("that doesn't look like an Anthropic API key (it starts with sk-)")
    keys.put(account, value)


def set_claude_access(conn: sqlite3.Connection, racket_id: str, access: str) -> list[str]:
    """How this racket's Consigliere reaches Claude: 'family' (default), 'code' or 'api'."""
    if access not in ("family", "code", "api"):
        raise BooksError("Claude access is the family default, Claude Code or API key")
    with transaction(conn):
        racket = _live_racket(conn, racket_id)
        settings = dict(racket.settings)
        claude = dict(settings.get("claude") or {})
        if (claude.get("access") or "family") == access:
            return []
        if access == "family":
            claude.pop("access", None)
        else:
            claude["access"] = access
        settings["claude"] = claude
        conn.execute(
            "UPDATE rackets SET settings = ? WHERE id = ?",
            (json.dumps(settings, sort_keys=True), racket_id),
        )
        ledger.write(
            conn, ACTOR, "flags_changed", racket_id=racket_id, detail={"claude_access": access}
        )
    return ["claude_access"]


def apply_auto_merge(conn: sqlite3.Connection, settings: Settings, racket_id: str) -> list[str]:
    """After Don turns on automatic merging (D-050): tasks already waiting in Review that
    target the base branch move to the work branch and are merged there, by the same
    guarded code (`automerge.try_merge`). Tasks with their own target are left alone.
    Returns one line per task, for the toast."""
    from borgata import automerge
    from borgata.capo import turf
    from borgata.local_urls import local_url, parse_local_url

    racket = _live_racket(conn, racket_id)
    if not branches.auto_merge_on(racket):
        return []
    work = turf.work_branch(racket)
    if work in branches.protected(racket):
        return []
    try:
        turf.ensure_branch(racket, work)
    except turf.TurfError as exc:
        return [f"couldn't create the work branch {work!r}: {str(exc)[-160:]}"]
    out: list[str] = []
    for row in conn.execute(
        "SELECT id FROM jobs WHERE racket_id = ? AND status = 'in_review' "
        "AND target_branch IS NULL AND pr_url LIKE 'local://%'",
        (racket_id,),
    ).fetchall():
        job = jobs_repo.get(conn, row["id"])
        if job is None or not job.pr_url:
            continue
        repo, branch, base = parse_local_url(job.pr_url)
        if base != work:
            with transaction(conn):
                conn.execute(
                    "UPDATE jobs SET pr_url = ? WHERE id = ?",
                    (local_url(repo, branch, work), job.id),
                )
        outcome = automerge.try_merge(
            conn, racket, job, branch=branch, target=work, turf_root=settings.turf_root
        )
        note = (
            f"#{job.seq} merged into {work}"
            if outcome.merged
            else f"#{job.seq} waits: {outcome.detail}"
        )
        if not outcome.merged:
            with transaction(conn):
                family.put(conn, f"merge_wait:{job.id}", outcome.detail)
        out.append(note)
    return out
