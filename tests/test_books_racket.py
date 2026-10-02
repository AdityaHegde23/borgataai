"""The Books racket page: flags, pause, jobs, sit-downs, hits, tick log, lint (§13, §8.4)."""

from __future__ import annotations

import json

import pytest

from borgata.config import Settings
from borgata.db import ledger
from tests.books_support import Books, add_hit, add_job, add_sitdown, make_books
from tests.conftest import MakeRepo

FLAGS = {
    "priority": "P1",
    "crew": "claude",
    "consigliere_crew": "local",
    "deadline": "2026-10-01",
    "associates": "web_search, db_read ,web_search",
    "blessed": "on",
    "allow_escalation": "on",
}


@pytest.fixture
def books(settings: Settings, make_repo: MakeRepo) -> Books:
    return make_books(settings, make_repo, "alpha")


def test_racket_page(books: Books) -> None:
    page = books.get("/r/alpha")
    assert page.status_code == 200
    assert "alpha" in page.text and "unblessed" in page.text
    assert books.racket()["dossier_path"].endswith(".borgata/dossier")
    assert books.racket()["dossier_path"] in page.text
    assert "vscode://file" in page.text
    assert books.get("/r/ghost").status_code == 404


def test_set_flags(books: Books) -> None:
    res = books.post("/r/alpha/flags", FLAGS)
    assert res.status_code == 303 and res.headers["location"].startswith("/r/alpha?ok=")
    row = books.racket()
    assert (row["priority"], row["crew"], row["consigliere_crew"]) == ("P1", "claude", "local")
    assert row["blessed"] == 1 and row["allow_escalation"] == 1
    assert row["deadline"] == "2026-10-01"
    assert json.loads(row["associates"]) == ["web_search", "db_read"]
    (payload,) = books.payloads("flag_changed")
    assert payload == {
        "fields": ["associates", "blessed", "crew", "deadline", "priority"],
    }
    (entry,) = books.ledger("flags_changed")
    assert entry["actor"] == "don"
    assert json.loads(entry["detail"])["priority"] == ["P3", "P1"]
    assert len(books.ledger("racket_blessed")) == 1

    # Same form again: nothing changes, nothing is written.
    books.post("/r/alpha/flags", FLAGS)
    assert len(books.whispers("flag_changed")) == 1

    # Unchecked boxes are absent from the form: unbless, no escalation.
    unchecked = {k: v for k, v in FLAGS.items() if k not in ("blessed", "allow_escalation")}
    books.post("/r/alpha/flags", unchecked)
    row = books.racket()
    assert row["blessed"] == 0 and row["allow_escalation"] == 0
    assert len(books.ledger("racket_unblessed")) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"priority": "P9"},
        {"crew": "gpt"},
        {"deadline": "next friday"},
        {"associates": "Bad Name"},
    ],
)
def test_flags_rejected(books: Books, bad: dict[str, str]) -> None:
    assert books.post("/r/alpha/flags", {**FLAGS, **bad}).status_code == 400
    assert books.racket()["priority"] == "P3"
    assert books.whispers("flag_changed") == []


def test_archived_racket_refuses_changes(books: Books) -> None:
    books.conn.execute("UPDATE rackets SET status = 'archived'")
    res = books.post("/r/alpha/flags", FLAGS)
    assert res.status_code == 400 and "archived" in res.text
    assert books.post("/r/alpha/jobs", {"title": "x"}).status_code == 400
    assert books.racket()["blessed"] == 0


def test_pause_and_resume(books: Books) -> None:
    assert books.post("/r/alpha/pause").status_code == 303
    assert books.racket()["status"] == "paused"
    assert books.post("/r/alpha/pause").status_code == 400  # already paused
    assert "Resume" in books.get("/r/alpha").text
    books.post("/r/alpha/resume")
    assert books.racket()["status"] == "active"
    assert books.payloads("flag_changed") == [
        {"fields": ["status"], "status": "paused"},
        {"fields": ["status"], "status": "active"},
    ]
    assert len(books.ledger("racket_paused")) == len(books.ledger("racket_resumed")) == 1


def test_add_job(books: Books) -> None:
    form = {"title": " Fix login ", "description": "The form 500s", "priority": "1"}
    assert books.post("/r/alpha/jobs", {**form, "critical": "on"}).status_code == 303
    job = books.conn.execute("SELECT * FROM jobs").fetchone()
    assert (job["title"], job["source"], job["priority"], job["critical"]) == (
        "Fix login",
        "don",
        1,
        1,
    )
    assert job["status"] == "backlog"
    (w,) = books.whispers("job_added")
    assert (w["racket_id"], w["job_id"]) == ("alpha", job["id"])
    assert books.ledger("job_added")[0]["job_id"] == job["id"]
    assert "Fix login" in books.get("/r/alpha/fragments/kanban").text

    assert books.post("/r/alpha/jobs", {"title": "  "}).status_code == 400
    assert books.post("/r/alpha/jobs", {"title": "x", "priority": "9"}).status_code == 400
    assert books.post("/r/ghost/jobs", {"title": "x"}).status_code == 404
    assert len(books.whispers("job_added")) == 1


def test_answer_sitdown(books: Books) -> None:
    job = add_job(books.conn, "alpha", "Migrate", "sitdown")
    add_sitdown(
        books.conn,
        "s-1",
        "alpha",
        job_id=job,
        question="Postgres or SQLite?",
        options=["Postgres", "SQLite"],
        context="The export needs <joins>.",
    )
    page = books.get("/r/alpha").text
    assert "Postgres or SQLite?" in page and 'data-v="SQLite"' in page
    assert "The export needs &lt;joins&gt;." in page

    res = books.post("/r/alpha/sitdowns/s-1/answer", {"answer": "SQLite, keep it local"})
    assert res.status_code == 303
    row = books.conn.execute("SELECT * FROM sitdowns WHERE id = 's-1'").fetchone()
    assert (row["status"], row["answer"]) == ("answered", "SQLite, keep it local")
    assert row["answered_at"]
    (w,) = books.whispers("sitdown_answered")
    assert json.loads(w["payload"]) == {"sitdown": "s-1"}
    assert (w["racket_id"], w["job_id"]) == ("alpha", job)
    (entry,) = books.ledger("sitdown_answered")
    assert "SQLite" not in (entry["detail"] or "")  # the answer stays on the racket page
    assert "Postgres or SQLite?" not in books.get("/r/alpha").text

    again = books.post("/r/alpha/sitdowns/s-1/answer", {"answer": "Postgres"})
    assert again.status_code == 404
    add_sitdown(books.conn, "s-2", "alpha")
    assert books.post("/r/alpha/sitdowns/s-2/answer", {"answer": "  "}).status_code == 400
    assert books.post("/r/beta/sitdowns/s-2/answer", {"answer": "x"}).status_code == 404


def test_recent_hits(books: Books) -> None:
    job = add_job(
        books.conn, "alpha", "Export", "in_review", pr_url="https://github.com/x/y/pull/7"
    )
    result = {
        "structured": {"status": "done", "summary": "Added export", "learnings": ["Use UTC"]},
        "text": "...",
    }
    add_hit(
        books.conn,
        "h-1",
        "alpha",
        "succeeded",
        job_id=job,
        result=result,
        cost_usd=1.5,
        started_at="2026-09-24T07:00:00.000Z",
        ended_at="2026-09-24T07:12:03.000Z",
    )
    add_job(books.conn, "alpha", "Evil", pr_url="javascript:alert(1)")
    page = books.get("/r/alpha/fragments/live").text
    assert "Added export" in page and "Use UTC" in page
    assert "12m 03s" in page and "$1.50" in page
    assert 'href="https://github.com/x/y/pull/7"' in page
    assert "javascript:alert" not in page


def test_tick_log_paginates(books: Books) -> None:
    for i in range(55):
        ledger.write(books.conn, "consigliere:alpha", f"tool_{i:02d}", racket_id="alpha")
    ledger.write(books.conn, "consigliere:beta", "other_racket", racket_id="beta")
    first = books.get("/r/alpha").text
    assert "tool_54" in first and "tool_05" in first and "tool_04" not in first
    assert "page 1 of 2" in first and "other_racket" not in first
    second = books.get("/r/alpha/fragments/live?page=1").text
    assert "tool_04" in second and "tool_00" in second and "tool_05" not in second


def test_lint_findings(books: Books) -> None:
    assert "Last lint" not in books.get("/r/alpha").text
    findings = [{"page": "context", "problem": "broken link"}, "orphan: gotchas"]
    books.conn.execute(
        "INSERT INTO family (key, value) VALUES ('dossier_lint:alpha', ?)", (json.dumps(findings),)
    )
    page = books.get("/r/alpha").text
    assert "Last lint" in page and "broken link" in page and "orphan: gotchas" in page


def test_blessing_from_the_books_creates_the_onboarding_job(books: Books) -> None:
    books.post("/r/alpha/flags", FLAGS)
    books.post("/r/alpha/flags", FLAGS)
    rows = books.conn.execute("SELECT title FROM jobs WHERE racket_id = 'alpha'").fetchall()
    assert [r["title"] for r in rows if r["title"].startswith("Onboarding")] != []
    assert len([r for r in rows if r["title"].startswith("Onboarding")]) == 1


def test_flags_set_git_author(books: Books) -> None:
    form = {**FLAGS, "author_name": "Don Corleone", "author_email": "don@client.example"}
    assert books.post("/r/alpha/flags", form).status_code == 303
    git = json.loads(books.racket()["settings"])["git"]
    assert (git["author_name"], git["author_email"]) == ("Don Corleone", "don@client.example")
    assert 'value="don@client.example"' in books.get("/r/alpha").text


@pytest.mark.parametrize(
    "bad",
    [
        {"author_name": "Don", "author_email": ""},
        {"author_name": "", "author_email": "don@client.example"},
        {"author_name": "Don", "author_email": "not-an-email"},
    ],
)
def test_git_author_rejected(books: Books, bad: dict[str, str]) -> None:
    assert books.post("/r/alpha/flags", {**FLAGS, **bad}).status_code == 400
    assert "author_email" not in json.loads(books.racket()["settings"])["git"]


def test_racket_page_shell(books: Books) -> None:
    page = books.get("/r/alpha").text
    for text in ('id="sidebar"', 'data-racket="alpha"', 'id="kanban"', 'id="new-task"'):
        assert text in page
    side = books.get("/fragments/sidebar?at=/r/alpha")
    assert side.status_code == 200 and 'data-racket="alpha"' in side.text


def test_actions_land_on_their_tab(books: Books) -> None:
    res = books.post("/r/alpha/jobs", {"title": "Fix login", "priority": "3"})
    assert res.headers["location"].endswith("#board") and "?ok=" in res.headers["location"]
    assert books.post("/r/alpha/pause", {}).headers["location"].endswith("#board")


def test_where_work_goes(books: Books) -> None:
    """D-035: a racket can be kept local, and moved to its git host once it has an origin."""
    assert books.post("/r/alpha/flags", {**FLAGS, "front": "local"}).status_code == 303
    assert books.racket()["front"] == "local"
    assert books.post("/r/alpha/flags", {**FLAGS, "front": "github"}).status_code == 303
    assert books.racket()["front"] == "github"
    assert books.post("/r/alpha/flags", {**FLAGS, "front": "gitea"}).status_code == 400

    import subprocess

    books.post("/r/alpha/flags", {**FLAGS, "front": "local"})
    repo = books.racket()["racket_path"]
    subprocess.run(["git", "-C", repo, "remote", "remove", "origin"], check=True)
    res = books.post("/r/alpha/flags", {**FLAGS, "front": "github"})
    assert res.status_code == 400 and "no origin remote" in res.text
    assert books.racket()["front"] == "local"


def test_paused_racket_is_quiet_on_the_books(books: Books) -> None:
    """D-033: Don paused it — no sit-down counts or flags anywhere but its own page."""
    add_sitdown(books.conn, "s-1", "alpha", question="Postgres or SQLite?")
    assert "1 sit-down" in books.get("/").text
    books.post("/r/alpha/pause", {})
    home = books.get("/").text
    assert "1 sit-down" not in home and "0 sit-downs" in home
    assert "Postgres or SQLite?" in books.get("/r/alpha").text  # still answerable there


def test_dons_bank_close_sticks(books: Books) -> None:
    books.post("/family/bank", {"state": "closed"})
    detail = json.loads(
        books.conn.execute("SELECT value FROM family WHERE key = 'bank_detail'").fetchone()[0]
    )
    assert detail["by"] == "don"
    books.post("/family/bank", {"state": "open"})
    assert books.conn.execute("SELECT 1 FROM family WHERE key = 'bank_detail'").fetchone() is None


def test_delete_task_from_the_board(books: Books) -> None:
    books.post("/r/alpha/jobs", {"title": "Fix login", "priority": "3"})
    job_id = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    add_sitdown(books.conn, "s-1", "alpha", job_id=job_id)
    hit = "h-del1"
    add_hit(books.conn, hit, "alpha", "running", job_id=job_id)
    res = books.post(f"/r/alpha/jobs/{job_id}/delete", {})
    assert res.status_code == 303 and "Task%20deleted" in res.headers["location"]
    row = books.conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    assert row[0] == "cancelled"
    assert books.conn.execute("SELECT status FROM sitdowns").fetchone()[0] == "cancelled"
    [kill] = books.whispers("kill_hit")
    assert json.loads(kill["payload"])["hit"] == hit
    assert "Fix login" not in books.get("/r/alpha/fragments/kanban").text
    assert books.post(f"/r/alpha/jobs/{job_id}/delete", {}).status_code == 303  # idempotent
    assert books.post("/r/alpha/jobs/j-nope/delete", {}).status_code == 404


def test_sitdown_shows_earlier_answers_on_the_same_task(books: Books) -> None:
    books.post("/r/alpha/jobs", {"title": "Fix login", "priority": "3"})
    job_id = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    add_sitdown(books.conn, "s-1", "alpha", job_id=job_id, question="Which provider?")
    books.conn.execute(
        "UPDATE sitdowns SET status='answered', answer='Okta', answered_at=created_at, "
        "created_at='2026-01-01T00:00:00.000Z' WHERE id='s-1'"
    )
    add_sitdown(books.conn, "s-2", "alpha", job_id=job_id, question="SSO or passwords too?")
    page = books.get("/r/alpha").text
    assert "Earlier on this task (1)" in page and "Which provider?" in page and "Okta" in page
    assert "Task: <strong>Fix login</strong>" in page


def test_onboarding_runs_off_the_board(books: Books) -> None:
    books.post("/r/alpha/flags", FLAGS)  # blessing creates the onboarding job
    kanban = books.get("/r/alpha/fragments/kanban").text
    assert "Onboarding:" not in kanban and "Learning this racket" in kanban


def test_dismiss_a_sitdown(books: Books) -> None:
    add_sitdown(books.conn, "s-1", "alpha", question="What should we build first?")
    res = books.post("/r/alpha/sitdowns/s-1/dismiss", {})
    assert res.status_code == 303 and res.headers["location"].endswith("#sitdowns")
    assert books.conn.execute("SELECT status FROM sitdowns").fetchone()[0] == "cancelled"
    assert books.whispers("sitdown_dismissed")
    assert "What should we build first?" not in books.get("/r/alpha").text
    assert books.post("/r/alpha/sitdowns/s-1/dismiss", {}).status_code == 404


def test_task_popup_shows_why_it_is_blocked_and_its_runs(books: Books) -> None:
    from borgata.db import kickups

    books.post("/r/alpha/jobs", {"title": "Begin CLI", "description": "Build **begin**"})
    job_id = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    books.conn.execute("UPDATE jobs SET status = 'blocked' WHERE id = ?", (job_id,))
    kickups.add(
        books.conn,
        "alpha",
        "blocked",
        "Begin CLI: obsolete after plan v0.2",
        metrics={"job_id": job_id},
    )
    add_hit(books.conn, "h-run1", "alpha", "running", job_id=job_id)
    page = books.get(f"/r/alpha/jobs/{job_id}")
    assert page.status_code == 200
    for text in (
        "Why it needs you",
        "obsolete after plan v0.2",
        "<strong>begin</strong>",
        "Happening now",
        "/fragments/hits/h-run1/log",
        "Send back",
        "Delete task",
    ):
        assert text in page.text, text
    assert f'hx-get="/r/alpha/jobs/{job_id}"' in books.get("/r/alpha/fragments/kanban").text
    assert books.get("/r/alpha/jobs/j-nope").status_code == 404


def test_send_back_a_blocked_task_with_a_note(books: Books) -> None:
    books.post("/r/alpha/jobs", {"title": "Begin CLI"})
    job_id = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    assert books.post(f"/r/alpha/jobs/{job_id}/send-back", {"note": "x"}).status_code == 400
    books.conn.execute("UPDATE jobs SET status = 'blocked' WHERE id = ?", (job_id,))
    res = books.post(f"/r/alpha/jobs/{job_id}/send-back", {"note": "Fold it into Phase 1"})
    assert res.status_code == 303
    assert books.conn.execute("SELECT status FROM jobs").fetchone()[0] == "ready"
    note = books.conn.execute(
        "SELECT value FROM family WHERE key = ?", (f"don_note:{job_id}",)
    ).fetchone()[0]
    assert note == "Fold it into Phase 1" and books.whispers("job_sent_back")


def test_answered_task_says_so_on_the_board(books: Books) -> None:
    books.post("/r/alpha/jobs", {"title": "Start"})
    job_id = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    add_sitdown(books.conn, "s-1", "alpha", job_id=job_id)
    books.post("/r/alpha/sitdowns/s-1/answer", {"answer": "go"})
    books.conn.execute("UPDATE jobs SET status = 'ready' WHERE id = ?", (job_id,))
    assert "answered · next up" in books.get("/r/alpha/fragments/kanban").text
    assert "Your answer is in" in books.get(f"/r/alpha/jobs/{job_id}").text


def test_cards_show_time_in_the_current_stage(books: Books) -> None:
    books.post("/r/alpha/jobs", {"title": "Fix login"})
    job_id = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    books.conn.execute("UPDATE jobs SET priority = 2 WHERE id = ?", (job_id,))
    first = books.conn.execute("SELECT status_at FROM jobs").fetchone()[0]
    assert first  # set on insert, untouched by a non-status update
    books.conn.execute("UPDATE jobs SET status_at = '2026-01-01T00:00:00.000Z'")
    books.conn.execute("UPDATE jobs SET status = 'in_progress' WHERE id = ?", (job_id,))
    moved = books.conn.execute("SELECT status_at FROM jobs").fetchone()[0]
    assert moved > "2026-01-01T00:00:00.000Z"  # the trigger restamps on a status change
    books.conn.execute(
        "UPDATE jobs SET status_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-65 minutes')"
    )
    assert 'class="age"' in books.get("/r/alpha/fragments/kanban").text
    assert "1h 5m" in books.get("/r/alpha/fragments/kanban").text


def test_static_files_are_cache_busted(books: Books) -> None:
    page = books.get("/r/alpha").text
    assert "/static/books.js?v=" in page and "/static/books.css?v=" in page
    assert (
        "hx-on::after-request=\"borgataOpen('job-dialog')\""
        in books.get("/r/alpha/fragments/kanban").text
        or "Nothing to do" in books.get("/r/alpha/fragments/kanban").text
    )


def test_since_filter() -> None:
    from datetime import UTC, datetime

    from borgata.books.web import fmt_since

    now = datetime(2026, 10, 2, 12, 0, tzinfo=UTC)
    assert fmt_since("2026-10-02T11:59:30.000Z", now) == "30s"
    assert fmt_since("2026-10-02T11:48:00.000Z", now) == "12m"
    assert fmt_since("2026-10-02T10:55:00.000Z", now) == "1h 5m"
    assert fmt_since("2026-09-30T09:00:00.000Z", now) == "2d 3h"
    assert fmt_since(None, now) == "" and fmt_since("nope", now) == ""


def test_work_branch_and_merge_settings(books: Books) -> None:
    form = {**FLAGS, "work_branch": "dev", "merging": "auto"}
    assert books.post("/r/alpha/flags", form).status_code == 303
    git = json.loads(books.racket()["settings"])["git"]
    assert (git["work_branch"], git["auto_merge"]) == ("dev", True)
    books.post("/r/alpha/flags", {**FLAGS, "work_branch": "dev"})  # an old form: unchanged
    assert json.loads(books.racket()["settings"])["git"]["auto_merge"] is True
    books.post("/r/alpha/flags", {**form, "merging": "wait"})
    assert json.loads(books.racket()["settings"])["git"]["auto_merge"] is False
    # Automatic merging needs a work branch, and never main.
    res = books.post("/r/alpha/flags", {**FLAGS, "work_branch": "", "merging": "auto"})
    assert res.status_code == 400 and "needs a work branch" in res.text
    res = books.post("/r/alpha/flags", {**FLAGS, "work_branch": "main", "merging": "auto"})
    assert res.status_code == 400 and "protected" in res.text
    assert books.post("/r/alpha/flags", {**FLAGS, "work_branch": "a..b"}).status_code == 400
    page = books.get("/r/alpha").text
    assert "Work branch" in page and "Merge automatically into the work branch" in page


def test_task_with_its_own_target_branch(books: Books) -> None:
    books.post("/r/alpha/jobs", {"title": "Hotfix", "target_branch": "release/1"})
    assert books.conn.execute("SELECT target_branch FROM jobs").fetchone()[0] == "release/1"
    assert books.post("/r/alpha/jobs", {"title": "x", "target_branch": "-bad"}).status_code == 400


def test_sitdown_questions_are_formatted(books: Books) -> None:
    from borgata.books.web import fmt_agent_text

    html = str(fmt_agent_text("I need your calls: (1) Which stack? (2) Tests too? <b>x</b>"))
    assert "<ol>" in html and "<li>Which stack?</li>" in html and "&lt;b&gt;" in html
    assert "<ol>" not in str(fmt_agent_text("Just one question (with a note)?"))
    add_sitdown(books.conn, "s-1", "alpha", question="Calls: (1) Python or Node? (2) CLI or SDK?")
    page = books.get("/r/alpha").text
    assert "<li>Python or Node?</li>" in page


def test_review_button_only_while_in_review(books: Books) -> None:
    for title in ("Waiting", "Done", "Retrying"):
        books.post("/r/alpha/jobs", {"title": title})
    url = "local:///tmp/x?base=main#agent/j"
    for title, status in (("Waiting", "in_review"), ("Done", "done"), ("Retrying", "vetting")):
        books.conn.execute(
            "UPDATE jobs SET status = ?, pr_url = ? WHERE title = ?", (status, url, title)
        )
    kanban = books.get("/r/alpha/fragments/kanban").text
    assert kanban.count("Review changes") == 1
    done = books.conn.execute("SELECT id FROM jobs WHERE title = 'Done'").fetchone()[0]
    assert "Review changes" not in books.get(f"/r/alpha/jobs/{done}").text
