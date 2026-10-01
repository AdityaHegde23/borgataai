"""Shared helpers for the Books tests: a TestClient on a migrated tmp DB, plus row helpers."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient
from httpx2 import Response

from borgata.books.app import create_app
from borgata.clock import now_iso
from borgata.config import Settings
from borgata.db.connection import connect
from borgata.db.migrate import migrate
from borgata.models import Racket
from borgata.plugins.registry import get_registry
from borgata.recruiter import enlist, survey
from tests.conftest import MIGRATIONS, MakeRepo, pushing

BASE = "http://127.0.0.1:8765"
ORIGIN = {"origin": BASE}


@dataclass
class Books:
    client: TestClient
    settings: Settings
    conn: sqlite3.Connection

    def get(self, url: str) -> Response:
        return self.client.get(url)

    def post(self, url: str, data: dict[str, Any] | None = None, **kw: Any) -> Response:
        headers = {**ORIGIN, **kw.pop("headers", {})}
        return self.client.post(url, data=data, headers=headers, follow_redirects=False, **kw)

    def whispers(self, type_: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM whispers WHERE type = ? ORDER BY id", (type_,)
        ).fetchall()

    def payloads(self, type_: str) -> list[Any]:
        return [json.loads(w["payload"]) if w["payload"] else None for w in self.whispers(type_)]

    def ledger(self, action: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM ledger WHERE action = ? ORDER BY id", (action,)
        ).fetchall()

    def count(self, table: str) -> int:
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def racket(self, racket_id: str = "alpha") -> sqlite3.Row:
        return self.conn.execute("SELECT * FROM rackets WHERE id = ?", (racket_id,)).fetchone()


def make_books(settings: Settings, make_repo: MakeRepo, *rackets: str) -> Books:
    conn = connect(settings.db_path)
    migrate(conn, MIGRATIONS)
    for name in rackets:
        enlist_racket(conn, settings, make_repo, name)
    client = TestClient(create_app(settings), base_url=BASE)
    return Books(client, settings, conn)


def enlist_racket(
    conn: sqlite3.Connection, settings: Settings, make_repo: MakeRepo, name: str
) -> Racket:
    return enlist(conn, pushing(survey(make_repo(name))), get_registry(), settings.dossiers_root)


def add_job(
    conn: sqlite3.Connection,
    racket_id: str,
    title: str,
    status: str = "backlog",
    *,
    created_at: str | None = None,
    done_at: str | None = None,
    pr_url: str | None = None,
) -> str:
    job_id = f"j-{title.lower().replace(' ', '-')}"
    now = created_at or now_iso()
    conn.execute(
        "INSERT INTO jobs (id, racket_id, title, source, status, created_at, updated_at, "
        "done_at, pr_url) VALUES (?, ?, ?, 'don', ?, ?, ?, ?, ?)",
        (job_id, racket_id, title, status, now, now, done_at, pr_url),
    )
    return job_id


def add_hit(
    conn: sqlite3.Connection,
    hit_id: str,
    racket_id: str | None,
    status: str = "running",
    *,
    job_id: str | None = None,
    result: dict[str, Any] | None = None,
    cost_usd: float | None = None,
    started_at: str | None = None,
    ended_at: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO hits (id, racket_id, job_id, role, crew, model, status, started_at, "
        "ended_at, cost_usd, result) VALUES (?, ?, ?, 'capo', 'claude', 'opus', ?, ?, ?, ?, ?)",
        (
            hit_id,
            racket_id,
            job_id,
            status,
            started_at,
            ended_at,
            cost_usd,
            json.dumps(result) if result is not None else None,
        ),
    )


def add_sitdown(
    conn: sqlite3.Connection,
    sitdown_id: str,
    racket_id: str,
    *,
    job_id: str | None = None,
    question: str = "Which database?",
    options: list[str] | None = None,
    context: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO sitdowns (id, racket_id, job_id, thread_id, question, options, context, "
        "urgency, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'high', ?)",
        (
            sitdown_id,
            racket_id,
            job_id,
            racket_id,
            question,
            json.dumps(options) if options is not None else None,
            context,
            now_iso(),
        ),
    )
