"""#62: plain folders, the local front, start now, setup checklist, board, local review."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from borgata.books import folders
from borgata.books.app import create_app
from borgata.config import Settings
from borgata.db.connection import connect
from borgata.db.migrate import migrate
from borgata.fronts.local import LocalFront
from borgata.local_urls import local_url, parse_local_url
from borgata.plugins.registry import get_registry
from borgata.recruiter import EnlistError, enlist, survey
from tests.conftest import MIGRATIONS

BASE = "http://127.0.0.1:8765"
ORIGIN = {"origin": BASE}


@pytest.fixture
def books(settings: Settings) -> TestClient:
    migrate(connect(settings.db_path), MIGRATIONS)
    return TestClient(create_app(settings), base_url=BASE)


def _plain_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "side-project"
    folder.mkdir()
    (folder / "pyproject.toml").write_text("[project]\nname='x'\n")
    (folder / ".env").write_text("TOKEN=abc\n")
    (folder / "main.py").write_text("print('hi')\n")
    return folder


def test_a_plain_folder_is_enlisted_only_with_init_git(settings: Settings, tmp_path: Path) -> None:
    conn = connect(settings.db_path)
    migrate(conn, MIGRATIONS)
    folder = _plain_folder(tmp_path)
    draft = survey(folder)
    assert draft.needs_git and draft.fields["front"] == "local"
    assert draft.fields["trade"] == "python"
    with pytest.raises(EnlistError, match="initialise git"):
        enlist(conn, draft, get_registry())
    racket = enlist(conn, survey(folder), get_registry(), init_git=True)
    assert (folder / ".git").is_dir() and ".env" in (folder / ".gitignore").read_text()
    tracked = subprocess.run(
        ["git", "-C", str(folder), "ls-files"], capture_output=True, text=True
    ).stdout.split()
    assert "main.py" in tracked and ".env" not in tracked
    assert racket.front == "local"


def test_enlist_with_start_now_blesses_and_onboards(
    books: TestClient, settings: Settings, tmp_path: Path
) -> None:
    folder = _plain_folder(tmp_path)
    res = books.post(
        "/rackets/enlist",
        headers=ORIGIN,
        follow_redirects=False,
        data={
            "racket_path": str(folder),
            "id": "side",
            "name": "Side",
            "trade": "python",
            "front": "local",
            "base_branch": "main",
            "init_git": "on",
            "start_now": "on",
        },
    )
    assert res.status_code == 303
    conn = connect(settings.db_path)
    assert conn.execute("SELECT blessed FROM rackets WHERE id='side'").fetchone()[0] == 1
    assert conn.execute("SELECT title FROM jobs").fetchone()[0].startswith("Onboarding")
    assert conn.execute("SELECT 1 FROM family WHERE key='consigliere_wake:side'").fetchone()
    page = books.get("/r/side").text
    assert "Setup" in page and "Knowledge base built" in page and "To do" in page


def test_folder_browser_stays_under_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "code" / "proj" / ".git").mkdir(parents=True)
    (home / ".secret").mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    top = folders.listing("")
    assert [d["name"] for d in top["dirs"]] == ["code"] and top["parent"] is None
    code = folders.listing(str(home / "code"))
    assert code["dirs"][0]["is_git"] is True
    assert folders.listing("/etc")["path"] == str(home.resolve())  # never outside home


def _repo_with_branch(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    git = ["git", "-C", str(repo), "-c", "user.name=d", "-c", "user.email=d@d"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a.txt").write_text("one\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    subprocess.run([*git, "checkout", "-qb", "agent/j-1"], check=True)
    (repo / "a.txt").write_text("two\n")
    subprocess.run([*git, "commit", "-qam", "feat: two"], check=True)
    subprocess.run([*git, "checkout", "-q", "main"], check=True)
    return repo


def test_local_front_urls_and_state(tmp_path: Path) -> None:
    repo = _repo_with_branch(tmp_path)
    url = LocalFront().open_pr(repo, "agent/j-1", "main", "t", "b")
    assert parse_local_url(url) == (repo.resolve(), "agent/j-1", "main") or parse_local_url(url)[
        1:
    ] == ("agent/j-1", "main")
    assert LocalFront().pr_state(url).state == "open"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=d",
            "-c",
            "user.email=d@d",
            "merge",
            "-q",
            "--no-ff",
            "--no-edit",
            "agent/j-1",
        ],
        check=True,
    )
    assert LocalFront().pr_state(url).state == "merged"
    assert parse_local_url(local_url(Path("/a b"), "x/y", "dev")) == (Path("/a b"), "x/y", "dev")


def test_local_review_merge_and_send_back(
    books: TestClient, settings: Settings, tmp_path: Path
) -> None:
    repo = _repo_with_branch(tmp_path)
    conn = connect(settings.db_path)
    enlist(conn, survey(repo), get_registry())
    url = local_url(repo, "agent/j-1", "main")
    for jid in ("j-1", "j-2"):
        conn.execute(
            "INSERT INTO jobs (id, racket_id, title, source, status, pr_url, created_at, "
            "updated_at) VALUES (?, 'r', 'Two', 'don', 'in_review', ?, 'x', 'x')",
            (jid, url),
        )
    page = books.get("/r/r/review/j-1").text
    assert "feat: two" in page and "+two" in page
    assert (
        books.post(
            "/r/r/review/j-2/send-back",
            headers=ORIGIN,
            data={"feedback": "use three"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert conn.execute("SELECT status FROM jobs WHERE id='j-2'").fetchone()[0] == "ready"
    assert (
        books.post("/r/r/review/j-1/merge", headers=ORIGIN, follow_redirects=False).status_code
        == 303
    )
    assert (repo / "a.txt").read_text() == "two\n"
    assert conn.execute("SELECT status FROM jobs WHERE id='j-1'").fetchone()[0] == "done"


def test_merge_refuses_a_dirty_or_wrong_checkout(
    books: TestClient, settings: Settings, tmp_path: Path
) -> None:
    repo = _repo_with_branch(tmp_path)
    conn = connect(settings.db_path)
    enlist(conn, survey(repo), get_registry())
    conn.execute(
        "INSERT INTO jobs (id, racket_id, title, source, status, pr_url, created_at, "
        "updated_at) VALUES ('j-1', 'r', 'Two', 'don', 'in_review', ?, 'x', 'x')",
        (local_url(repo, "agent/j-1", "main"),),
    )
    (repo / "a.txt").write_text("Don's own edit\n")
    page = books.get("/r/r/review/j-1").text  # the page says so before Don clicks (D-041)
    assert "merge yet" in page and "a.txt" in page and "disabled" in page
    res = books.post("/r/r/review/j-1/merge", headers=ORIGIN, follow_redirects=False)
    assert res.status_code >= 400 and "uncommitted changes in files this merge" in res.text
    assert (repo / "a.txt").read_text() == "Don's own edit\n"


def test_merge_goes_ahead_beside_unrelated_uncommitted_work(
    books: TestClient, settings: Settings, tmp_path: Path
) -> None:
    """D-045: Don's uncommitted work elsewhere in the checkout doesn't block a merge."""
    repo = _repo_with_branch(tmp_path)
    conn = connect(settings.db_path)
    enlist(conn, survey(repo), get_registry())
    conn.execute(
        "INSERT INTO jobs (id, racket_id, title, source, status, pr_url, created_at, "
        "updated_at) VALUES ('j-1', 'r', 'Two', 'don', 'in_review', ?, 'x', 'x')",
        (local_url(repo, "agent/j-1", "main"),),
    )
    (repo / "notes.md").write_text("Don's own notes\n")  # untracked, unrelated
    page = books.get("/r/r/review/j-1").text
    assert "merge yet" not in page
    res = books.post("/r/r/review/j-1/merge", headers=ORIGIN, follow_redirects=False)
    assert res.status_code == 303
    assert (repo / "a.txt").read_text() == "two\n"
    assert (repo / "notes.md").read_text() == "Don's own notes\n"  # untouched


def test_switching_to_automatic_merges_waiting_reviews_into_the_work_branch(
    books: TestClient, settings: Settings, tmp_path: Path
) -> None:
    """D-050: tasks already in Review move to the work branch and are merged there; main
    and Don's checkout are untouched."""
    repo = _repo_with_branch(tmp_path)
    conn = connect(settings.db_path)
    enlist(conn, survey(repo), get_registry())
    conn.execute(
        "INSERT INTO jobs (id, racket_id, title, source, status, pr_url, created_at, "
        "updated_at) VALUES ('j-1', 'r', 'Two', 'don', 'in_review', ?, 'x', 'x')",
        (local_url(repo, "agent/j-1", "main"),),
    )
    form = {
        "priority": "P3",
        "crew": "local",
        "consigliere_crew": "local",
        "work_branch": "dev",
        "merging": "auto",
    }
    res = books.post("/r/r/flags", headers=ORIGIN, data=form, follow_redirects=False)
    assert res.status_code == 303 and "merged%20into%20dev" in res.headers["location"]
    git = ["git", "-C", str(repo)]
    assert (
        subprocess.run([*git, "show", "dev:a.txt"], capture_output=True, text=True).stdout
        == "two\n"
    )
    assert (repo / "a.txt").read_text() == "one\n"  # main (checked out) untouched
    assert conn.execute("SELECT status FROM jobs WHERE id='j-1'").fetchone()[0] == "done"
