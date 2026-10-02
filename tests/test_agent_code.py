"""Agents on Claude Code (D-049): routing, and the MCP server that serves Borgata's tools."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from borgata import agent_route, keys
from borgata.agent_mcp import END_FILE, Server
from borgata.consigliere.runner import tick_context
from borgata.consigliere.shell import make_spec
from borgata.db import family as family_db
from borgata.db import hits as hits_repo
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from tests.conftest import Family
from tests.fakes import fake_registry


def _hit(family: Family) -> str:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="consigliere", model="m", racket_id="demo", job_id=None, crew="claude"
        )
        hits_repo.claim_start(family.db, hit_id)
    return hit_id


def _server(family: Family, tmp_path: Path) -> Server:
    ctx = tick_context(family.db, family.settings, fake_registry(), _hit(family))
    ctx.no_pause = True
    return Server(make_spec(ctx), tmp_path / END_FILE)


def _rpc(server: Server, method: str, **params: object) -> dict:  # type: ignore[type-arg]
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert reply is not None
    return reply["result"]


def test_mcp_server_lists_and_runs_the_tools_with_guards(family: Family, tmp_path: Path) -> None:
    server = _server(family, tmp_path)
    assert _rpc(server, "initialize")["serverInfo"]["name"] == "borgata"
    names = {t["name"] for t in _rpc(server, "tools/list")["tools"]}
    assert {"send_capo", "call_sitdown", "end_tick", "list_jobs"} <= names
    assert all(
        "racket_id" not in json.dumps(t)
        for t in _rpc(server, "tools/list")["tools"]
        if t["name"] in ("send_capo", "list_jobs")
    )  # isolation: no racket ids
    job = family.job()
    ok = _rpc(server, "tools/call", name="list_jobs", arguments={})
    assert not ok["isError"] and job.id in ok["content"][0]["text"]
    bad = _rpc(
        server, "tools/call", name="send_capo", arguments={"job_id": "j-nope", "contract": "x"}
    )
    assert bad["isError"] and "no job" in bad["content"][0]["text"]
    # Nothing can wait inside a Claude Code session: a sit-down never pauses.
    asked = _rpc(server, "tools/call", name="call_sitdown", arguments={"question": "Q?"})
    assert "carry on" in asked["content"][0]["text"]
    _rpc(server, "tools/call", name="end_tick", arguments={"summary": "all good"})
    assert json.loads((tmp_path / END_FILE).read_text())["summary"] == "all good"
    tools = [r["action"] for r in family.db.execute("SELECT action FROM ledger")]
    assert "tool:list_jobs" in tools and "tool:send_capo" in tools  # every call ledgered


def test_mcp_server_stops_at_the_step_budget(family: Family, tmp_path: Path) -> None:
    server = _server(family, tmp_path)
    server.spec.budget.used_steps = server.spec.budget.steps
    out = _rpc(server, "tools/call", name="list_jobs", arguments={})
    assert out["isError"] and "end_tick" in out["content"][0]["text"]


def test_routes(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    racket = rackets_repo.get(family.db, "demo")
    assert racket is not None
    assert agent_route.for_consigliere(family.db, family.settings, racket).kind == "local"
    family.db.execute("UPDATE rackets SET consigliere_crew = 'claude' WHERE id = 'demo'")
    racket = rackets_repo.get(family.db, "demo")
    assert racket is not None
    route = agent_route.for_consigliere(family.db, family.settings, racket)
    assert route.kind == "claude_code"  # the default: Don's plan
    saved: dict[str, str] = {}
    monkeypatch.setattr(keys, "get", lambda account: saved.get(account))
    family_db.put(family.db, agent_route.ACCESS_KEY, "api")
    assert agent_route.for_consigliere(family.db, family.settings, racket).kind == "claude_code"
    saved[keys.ANTHROPIC] = "sk-test-family"
    assert (
        agent_route.for_consigliere(family.db, family.settings, racket).key_account
        == keys.ANTHROPIC
    )
    saved[keys.racket_account("demo")] = "sk-test-racket"
    own = agent_route.for_consigliere(family.db, family.settings, racket)
    assert own.key_account == keys.racket_account("demo")
    family_db.put(family.db, "bank", "closed")
    assert agent_route.for_consigliere(family.db, family.settings, racket).kind == "local"
    assert agent_route.for_underboss(family.db, family.settings).kind == "local"


def test_family_settings_page(settings, make_repo, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from tests.books_support import make_books

    stored: dict[str, str] = {}
    monkeypatch.setattr(keys, "get", lambda a: stored.get(a))
    monkeypatch.setattr(keys, "put", lambda a, v: stored.__setitem__(a, v))
    monkeypatch.setattr(keys, "delete", lambda a: stored.pop(a, None))
    books = make_books(settings, make_repo, "alpha")
    page = books.get("/settings").text
    assert "Family settings" in page and "How agents reach Claude" in page
    assert 'href="/settings"' in books.get("/").text  # in the sidebar
    form = {
        "underboss_crew": "claude",
        "default_consigliere_crew": "claude",
        "access": "api",
        "api_key": "sk-ant-test-0123456789abcd",
    }
    assert books.post("/settings", form).status_code == 303
    assert stored[keys.ANTHROPIC].endswith("abcd")
    page = books.get("/settings").text
    assert "••••abcd" in page and "sk-ant-test" not in page  # masked, never shown
    row = books.conn.execute("SELECT value FROM family WHERE key = 'underboss_crew'").fetchone()
    assert row[0] == "claude"
    assert books.post("/settings", {**form, "api_key": "nope"}).status_code == 400
    books.post("/settings", {**form, "api_key": "", "remove_key": "on"})
    assert keys.ANTHROPIC not in stored
    # The project's own choice and key.
    flags = {
        "priority": "P3",
        "crew": "local",
        "consigliere_crew": "claude",
        "claude_access": "api",
        "api_key": "sk-ant-proj-0123456789wxyz",
    }
    assert books.post("/r/alpha/flags", flags).status_code == 303
    assert stored[keys.racket_account("alpha")].endswith("wxyz")
    page = books.get("/r/alpha").text
    assert "How the Consigliere reaches Claude" in page and "••••wxyz" in page
