"""POST safety for the Books: same-origin writes only, loopback hosts only (§13, §14)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from borgata import cli, cli_books
from borgata.books import guard
from borgata.books.app import create_app
from borgata.config import Settings
from borgata.db.connection import connect
from borgata.db.migrate import migrate
from tests.books_support import BASE, make_books
from tests.conftest import MIGRATIONS, MakeRepo


def test_post_needs_same_origin(settings: Settings, make_repo: MakeRepo) -> None:
    books = make_books(settings, make_repo, "alpha")
    url = "/r/alpha/jobs"
    form = {"title": "x"}
    assert books.client.post(url, data=form).status_code == 403  # no Origin, no Referer
    for bad in ("http://evil.example", "http://127.0.0.1:9999", "null"):
        assert books.post(url, form, headers={"origin": bad}).status_code == 403
    bad_ref = {"origin": "", "referer": "http://evil.example/r/alpha"}
    assert books.post(url, form, headers=bad_ref).status_code == 403
    assert books.whispers("job_added") == []

    # Browsers that send no Origin still send the Books' own Referer.
    referer_only = books.client.post(
        url, data=form, headers={"referer": f"{BASE}/r/alpha"}, follow_redirects=False
    )
    assert referer_only.status_code == 303
    assert books.post(url, form).status_code == 303
    assert len(books.whispers("job_added")) == 2


def test_refuses_foreign_hosts(settings: Settings, make_repo: MakeRepo) -> None:
    make_books(settings, make_repo)
    rebound = TestClient(create_app(settings), base_url="http://evil.example:8765")
    assert rebound.get("/").status_code == 403
    local = TestClient(create_app(settings), base_url="http://localhost:8765")
    assert local.get("/").status_code == 200


def test_guard_rules() -> None:
    assert guard.host_is_local("127.0.0.1:8765")
    assert guard.host_is_local("[::1]:8765")
    assert not guard.host_is_local("127.0.0.1.evil.example")
    assert not guard.host_is_local(None)
    assert guard.same_origin("127.0.0.1:8765", "http://127.0.0.1:8765", None)
    assert not guard.same_origin("127.0.0.1:8765", "http://127.0.0.1:8765.evil", None)
    assert not guard.same_origin("127.0.0.1:8765", "file://127.0.0.1:8765", None)
    assert guard.refusal("GET", {"host": "127.0.0.1:8765"}) is None
    assert guard.refusal("POST", {"host": "127.0.0.1:8765"}) is not None


def test_serve_binds_loopback(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    import uvicorn

    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(cli_books, "load_settings", lambda: settings)
    runner = CliRunner()
    assert runner.invoke(cli.app, ["books", "serve"]).exit_code == 1  # not migrated
    migrate(connect(settings.db_path), MIGRATIONS)
    result = runner.invoke(cli.app, ["books", "serve", "--port", "9001"])
    assert result.exit_code == 0, result.output
    assert seen == {"host": "127.0.0.1", "port": 9001, "log_level": "warning"}
