"""The Books home page: add racket, Morning Word, board and family controls (§13)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from borgata.books import queries
from borgata.books.web import fmt_ts
from borgata.clock import now_iso
from borgata.config import Settings
from tests.books_support import Books, add_hit, add_job, add_sitdown, make_books
from tests.conftest import MakeRepo


def _ago(hours: float) -> str:
    t = datetime.now(UTC) - timedelta(hours=hours)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _family(books: Books, key: str) -> str:
    return books.conn.execute("SELECT value FROM family WHERE key = ?", (key,)).fetchone()[0]


def test_empty_home(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo)
    page = books.get("/")
    assert page.status_code == 200
    assert "No rackets yet" in page.text
    assert "No Morning Word yet" in page.text
    assert 'sse-connect="/events"' in page.text


def test_morning_word(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo)
    word = {"text": "Alpha shipped the <export> job.", "at": "2026-09-24T07:00:00.000Z"}
    books.conn.execute(
        "INSERT INTO family (key, value) VALUES ('morning_word', ?)", (json.dumps(word),)
    )
    page = books.get("/").text
    assert "Alpha shipped the &lt;export&gt; job." in page
    assert fmt_ts("2026-09-24T07:00:00.000Z") in page


def test_add_racket_flow(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo)
    repo = make_repo("Shop Front")
    draft = books.post("/rackets/survey", {"path": str(repo)})
    assert draft.status_code == 200
    assert 'name="id" value="shop-front"' in draft.text
    # D-035: nothing is pushed until Don says so — the host is a hint, local is the default
    assert "<option selected>local</option>" in draft.text
    assert "origin is on github" in draft.text
    assert 'name="base_branch" value="main"' in draft.text

    form = {
        "racket_path": str(repo),
        "id": "shop",
        "name": "Shop",
        "trade": "generic",
        "front": "github",
        "base_branch": "main",
    }
    done = books.post("/rackets/enlist", form)
    assert done.status_code == 303 and done.headers["location"].startswith("/r/shop?ok=")
    row = books.racket("shop")
    assert row["name"] == "Shop" and row["blessed"] == 0
    assert books.ledger("racket_enlisted")[0]["actor"] == "don"
    assert (repo / ".borgata" / "dossier" / "raw").is_dir()  # D-037: in the racket
    assert "Shop" in books.get("/").text

    again = books.post("/rackets/enlist", form)
    assert again.status_code == 400 and "is taken" in again.text


def test_add_racket_problems(settings: Settings, make_repo: MakeRepo, tmp_path: Path) -> None:
    books = make_books(settings, make_repo)
    not_git = tmp_path / "plain"
    not_git.mkdir()
    page = books.post("/rackets/survey", {"path": str(not_git)})
    assert page.status_code == 200 and "Initialise git" in page.text  # plain folders are fine
    missing = books.post("/rackets/survey", {"path": str(tmp_path / "nowhere")})
    assert missing.status_code == 400 and "not a folder" in missing.text

    repo = make_repo("nohost", remote="https://gitlab.example.com/me/x.git")
    page = books.post("/rackets/survey", {"path": str(repo)})
    assert "a git host Borgata doesn" in page.text and "work stays local" in page.text
    form = {
        "racket_path": str(repo),
        "id": "nohost",
        "name": "nohost",
        "trade": "generic",
        "front": "gitea",
        "base_branch": "main",
    }
    page = books.post("/rackets/enlist", form)
    assert page.status_code == 400 and "unknown plugin" in page.text
    assert books.count("rackets") == 0


def test_board_columns_and_badges(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo, "alpha")
    c = books.conn
    add_job(c, "alpha", "Shipped", "done", done_at=now_iso())
    add_job(c, "alpha", "Old done", "done", done_at="2020-01-01T00:00:00.000Z")
    add_job(c, "alpha", "Coding", "in_progress")
    add_job(c, "alpha", "Checking", "vetting")
    add_job(c, "alpha", "Waiting", "ready")
    add_job(c, "alpha", "Stuck", "blocked")
    add_sitdown(c, "s-1", "alpha", question="Secret question detail")
    add_hit(c, "h-1", "alpha", "running")

    (row,) = queries.board(c)
    assert [j.title for j in row.done_today] == ["Shipped"]
    assert {j.title for j in row.in_progress} == {"Coding", "Checking"}
    assert [j.title for j in row.upcoming] == ["Waiting"]
    assert (row.sitdowns_open, row.blocked, row.running_hits, row.stale) == (1, 1, 1, False)

    page = books.get("/fragments/board").text
    assert "1 sit-down" in page and "1 blocked" in page and "1 running" in page
    assert "Secret question detail" not in page  # home shows the count only


def test_stale(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo, "alpha")
    c = books.conn
    assert not queries.is_stale(c, "alpha")  # no open jobs
    add_job(c, "alpha", "Fresh", created_at=_ago(1))
    assert not queries.is_stale(c, "alpha")
    add_job(c, "alpha", "Ancient", created_at=_ago(30))
    assert queries.is_stale(c, "alpha")  # no progress yet, oldest open job > 24 h
    c.execute("UPDATE rackets SET last_progress_at = ?", (_ago(2),))
    assert not queries.is_stale(c, "alpha")
    c.execute("UPDATE rackets SET last_progress_at = ?", (_ago(25),))
    assert queries.is_stale(c, "alpha")
    assert "stale" in books.get("/fragments/board").text


def test_lay_low(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo)
    assert books.post("/family/lay-low", {"on": "1"}).status_code == 303
    assert _family(books, "lying_low") == "1"
    assert "lying low" in books.get("/fragments/family").text
    books.post("/family/lay-low", {"on": "1", "now": "1"})
    books.post("/family/lay-low", {"on": "0", "now": "1"})
    assert books.payloads("lay_low") == [
        {"on": True, "now": False},
        {"on": True, "now": True},
        {"on": False, "now": False},
    ]
    assert _family(books, "lying_low") == "0"
    assert [r["actor"] for r in books.ledger("lay_low")] == ["don"] * 3


def test_bank(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo)
    assert "Close the Bank" in books.get("/").text  # absent key means open
    assert books.post("/family/bank", {"state": "closed"}).status_code == 303
    assert _family(books, "bank") == "closed"
    assert "Open the Bank" in books.get("/fragments/family").text
    books.post("/family/bank", {"state": "open"})
    assert books.payloads("bank_changed") == [{"state": "closed"}, {"state": "open"}]
    assert len(books.ledger("bank_changed")) == 2
    assert books.post("/family/bank", {"state": "maybe"}).status_code == 400


def test_family_sitdowns_on_home_and_answering(settings: Settings, make_repo: MakeRepo) -> None:
    books: Books = make_books(settings, make_repo)
    books.conn.execute(
        "INSERT INTO family_sitdowns (id, question, options, created_at) "
        "VALUES ('fs-1', 'Pause the P4 rackets?', '[\"yes\", \"no\"]', '2026-09-25T00:00:00Z')"
    )
    page = books.get("/")
    assert "Pause the P4 rackets?" in page.text and "yes · no" in page.text
    res = books.post("/family/sitdowns/fs-1", {"answer": "yes, until Friday"})
    assert res.status_code == 303
    row = books.conn.execute("SELECT status, answer FROM family_sitdowns").fetchone()
    assert (row["status"], row["answer"]) == ("answered", "yes, until Friday")
    assert books.whispers("family_sitdown_answered")
    assert "Pause the P4 rackets?" not in books.get("/").text


def test_help_and_local_times(settings: Settings, make_repo: MakeRepo) -> None:
    from borgata.books.web import fmt_ts

    books = make_books(settings, make_repo)
    page = books.get("/").text
    assert 'id="help"' in page and "How Borgata works" in page and "Consigliere" in page
    local = datetime.fromisoformat("2026-10-02T08:00:00+00:00").astimezone()
    hour = local.hour % 12 or 12
    ampm = "AM" if local.hour < 12 else "PM"
    assert fmt_ts("2026-10-02T08:00:00.000Z").startswith(
        f"{local:%Y-%m-%d} {hour}:{local:%M} {ampm}"
    )
    assert fmt_ts(None) == "–"
