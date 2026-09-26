from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from borgata.db import jobs
from borgata.db.connection import connect
from borgata.db.tx import transaction
from tests.conftest import MINIMAL


def _racket(db: sqlite3.Connection, tmp_path: Path) -> str:
    from borgata.db import rackets
    from borgata.manifest import Manifest

    rackets.insert_from_manifest(db, Manifest.model_validate(MINIMAL), tmp_path, tmp_path / "d")
    return "demo"


def test_create_get_list(db: sqlite3.Connection, tmp_path: Path) -> None:
    rid = _racket(db, tmp_path)
    a = jobs.create(db, rid, "second", priority=2)
    b = jobs.create(db, rid, "first", priority=1, critical=True)
    assert jobs.get(db, a.id) == a
    assert a.status == "backlog" and a.source == "don" and b.critical
    assert [j.title for j in jobs.list_for_racket(db, rid)] == ["first", "second"]
    assert jobs.list_for_racket(db, rid, "ready") == []


def test_checkout_is_atomic_under_concurrency(db: sqlite3.Connection, tmp_path: Path) -> None:
    job = jobs.create(db, _racket(db, tmp_path), "contested")
    db_path = Path(db.execute("PRAGMA database_list").fetchone()["file"])
    winners: list[str] = []
    barrier = threading.Barrier(8)

    def claim(n: int) -> None:
        conn = connect(db_path)
        barrier.wait()
        with transaction(conn):
            if jobs.checkout(conn, job.id, f"hit-{n}"):
                winners.append(f"hit-{n}")
        conn.close()

    threads = [threading.Thread(target=claim, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(winners) == 1
    claimed = db.execute("SELECT status, claimed_by FROM jobs WHERE id = ?", (job.id,)).fetchone()
    assert (claimed["status"], claimed["claimed_by"]) == ("in_progress", winners[0])


def test_checkout_refuses_jobs_not_open(db: sqlite3.Connection, tmp_path: Path) -> None:
    job = jobs.create(db, _racket(db, tmp_path), "x")
    jobs.set_status(db, job.id, "done")
    assert not jobs.checkout(db, job.id, "hit-1")
    assert db.execute("SELECT done_at FROM jobs").fetchone()[0] is not None
