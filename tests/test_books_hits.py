"""The Books hits page: running and queued hits across rackets, and kill requests (§13)."""

from __future__ import annotations

import json

from borgata.config import Settings
from tests.books_support import add_hit, add_job, make_books
from tests.conftest import MakeRepo


def test_hits_page_and_kill(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo, "alpha", "beta")
    c = books.conn
    job = add_job(c, "alpha", "Export", "in_progress")
    add_hit(c, "h-run", "alpha", "running", job_id=job, started_at="2026-09-24T07:00:00.000Z")
    add_hit(c, "h-queue", "beta", "queued")
    add_hit(c, "h-done", "alpha", "succeeded")

    page = books.get("/hits").text
    assert "h-run" in page and "h-queue" in page and "h-done" not in page
    assert page.index("h-run") < page.index("h-queue")  # running first
    assert "Export" in page

    res = books.post("/hits/h-run/kill")
    assert res.status_code == 303 and res.headers["location"] == "/hits"
    (w,) = books.whispers("kill_hit")
    assert json.loads(w["payload"]) == {"hit": "h-run"}
    assert (w["racket_id"], w["job_id"]) == ("alpha", job)
    (entry,) = books.ledger("kill_requested")
    assert entry["actor"] == "don" and json.loads(entry["detail"]) == {"hit": "h-run"}
    # The Books only ask; the engine does the killing.
    assert c.execute("SELECT status FROM hits WHERE id = 'h-run'").fetchone()[0] == "running"

    assert books.post("/hits/h-done/kill").status_code == 400
    assert books.post("/hits/h-ghost/kill").status_code == 404
    assert len(books.whispers("kill_hit")) == 1


def test_empty_hits_page(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo)
    assert "Nothing running or queued" in books.get("/fragments/hits").text
