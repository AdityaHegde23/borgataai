"""Job chains: serial numbers, dependencies, splits (D-043)."""

from __future__ import annotations

import sqlite3

import pytest

from borgata.db import chains
from borgata.db import jobs as jobs_repo
from tests.books_support import Books, make_books
from tests.conftest import MakeRepo


def _racket(db: sqlite3.Connection, rid: str) -> None:
    db.execute(
        "INSERT INTO rackets (id, name, trade, front, racket_path, context_path, rules_path, "
        "dossier_path, created_at, updated_at) VALUES (?, ?, 'generic', 'local', ?, 'c', 'r', "
        "'d', 'x', 'x')",
        (rid, rid, f"/r/{rid}"),
    )


def test_serial_numbers_per_racket(db: sqlite3.Connection) -> None:
    _racket(db, "a")
    _racket(db, "b")
    a1, a2 = jobs_repo.create(db, "a", "one"), jobs_repo.create(db, "a", "two")
    b1 = jobs_repo.create(db, "b", "uno")
    assert (a1.seq, a2.seq, b1.seq) == (1, 2, 1)


def test_dependencies_loops_and_other_rackets(db: sqlite3.Connection) -> None:
    _racket(db, "a")
    _racket(db, "b")
    one, two, three = (jobs_repo.create(db, "a", t) for t in ("one", "two", "three"))
    other = jobs_repo.create(db, "b", "elsewhere")
    chains.add_deps(db, two.id, "a", ["#1"])
    chains.add_deps(db, three.id, "a", [two.id])
    assert chains.why_not_start(db, three.id) == "waits on #2"
    with pytest.raises(chains.ChainError, match="loop"):
        chains.add_deps(db, one.id, "a", ["#3"])
    with pytest.raises(chains.ChainError, match="no task"):
        chains.add_deps(db, one.id, "a", [other.id])  # isolation: never across rackets
    with pytest.raises(chains.ChainError, match="itself"):
        chains.add_deps(db, one.id, "a", ["#1"])
    jobs_repo.set_status(db, two.id, "done")
    assert chains.why_not_start(db, three.id) is None
    assert chains.upstream(db, three.id) == {one.id, two.id}


def test_a_split_parent_waits_for_its_children_and_closes_after(db: sqlite3.Connection) -> None:
    _racket(db, "a")
    parent = jobs_repo.create(db, "a", "big")
    kid1 = jobs_repo.create(db, "a", "part 1", parent_id=parent.id)
    kid2 = jobs_repo.create(db, "a", "part 2", parent_id=parent.id)
    assert "split into #2, #3" in str(chains.why_not_start(db, parent.id))
    jobs_repo.set_status(db, kid1.id, "done")
    assert chains.close_finished_parents(db, "a") == []
    jobs_repo.set_status(db, kid2.id, "cancelled")
    assert chains.close_finished_parents(db, "a") == [parent.id]


def test_board_shows_serials_waits_and_the_chain(settings, make_repo: MakeRepo) -> None:  # type: ignore[no-untyped-def]
    books: Books = make_books(settings, make_repo, "alpha")
    books.post("/r/alpha/jobs", {"title": "Schema"})
    first = books.conn.execute("SELECT id FROM jobs").fetchone()[0]
    books.post("/r/alpha/jobs", {"title": "API", "depends_on": [first]})
    second = books.conn.execute("SELECT id FROM jobs WHERE title = 'API'").fetchone()[0]
    kanban = books.get("/r/alpha/fragments/kanban").text
    assert "#1</span> Schema" in kanban and "waits on #1" in kanban
    pop = books.get(f"/r/alpha/jobs/{second}").text
    assert "Waits on" in pop and "#1 Schema" in pop and "starts by itself" in pop
    assert "Then unlocks" in books.get(f"/r/alpha/jobs/{first}").text
    assert 'name="depends_on"' in books.get("/r/alpha").text
    bad = books.post("/r/alpha/jobs", {"title": "X", "depends_on": ["j-nope"]})
    assert bad.status_code == 400


def test_link_an_existing_task_from_the_popup(settings, make_repo: MakeRepo) -> None:  # type: ignore[no-untyped-def]
    books: Books = make_books(settings, make_repo, "alpha")
    for title in ("Schema", "API"):
        books.post("/r/alpha/jobs", {"title": title})
    ids = [r[0] for r in books.conn.execute("SELECT id FROM jobs ORDER BY seq")]
    res = books.post(f"/r/alpha/jobs/{ids[1]}/link", {"depends_on": ids[0]})
    assert res.status_code == 200 and "Waits on" in res.text and "#1 Schema" in res.text
    loop = books.post(f"/r/alpha/jobs/{ids[0]}/link", {"depends_on": ids[1]})
    assert loop.status_code == 400 and "loop" in loop.text


def test_popup_never_reads_as_a_dependency_that_isnt_there(settings, make_repo: MakeRepo) -> None:  # type: ignore[no-untyped-def]
    """Regression: the add-dependency form was labelled 'Waits on' with a task preselected."""
    books: Books = make_books(settings, make_repo, "alpha")
    for title in ("Schema", "API", "Docs"):
        books.post("/r/alpha/jobs", {"title": title})
    ids = [r[0] for r in books.conn.execute("SELECT id FROM jobs ORDER BY seq")]
    chains.add_deps(books.conn, ids[2], "alpha", [ids[1]])  # #3 waits on #2
    pop = books.get(f"/r/alpha/jobs/{ids[1]}").text  # #2: unlocks #3, waits on nothing
    assert "Waits on nothing" in pop and "Make this task wait for another" in pop
    assert "selected disabled>Choose a task" in pop
