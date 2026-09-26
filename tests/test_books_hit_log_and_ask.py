"""#55: the hit log viewer and 'Ask the Underboss' on the Books."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from borgata.books.app import create_app
from borgata.clock import now_iso
from borgata.db import hits as hits_repo
from borgata.db import ledger
from borgata.db.tx import transaction
from borgata.underboss.agent.runner import run_tick as underboss_tick
from tests.conftest import Family
from tests.fakes import Script, call, wire_registry

BASE = "http://127.0.0.1:8765"
STREAM = [
    {"type": "system", "subtype": "init", "session_id": "s-1", "model": "qwen3.8:27b"},
    {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "text", "text": "Looking at <b>calc.py</b> first."},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "calc.py"}},
            ]
        },
    },
    {
        "type": "user",
        "message": {
            "content": [{"type": "tool_result", "content": "def add(a, b):\n    return a - b"}]
        },
    },
    {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "name": "Bash",
                    "input": {"command": "git commit -m 'fix: add'"},
                }
            ]
        },
    },
    {"type": "result", "subtype": "success", "structured_output": {"summary": "fixed add"}},
]


def _client(family: Family) -> TestClient:
    return TestClient(create_app(family.settings), base_url=BASE)


def _capo_hit(family: Family, log: Path | None) -> str:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db,
            role="capo",
            model="qwen3.8:27b",
            racket_id="demo",
            job_id=family.job().id,
            crew="local",
        )
        family.db.execute(
            "UPDATE hits SET status='succeeded', log_path=?, started_at=? WHERE id=?",
            (str(log) if log else None, now_iso(), hit_id),
        )
    return hit_id


def test_capo_hit_log_renders_the_stream(family: Family) -> None:
    hit_dir = family.settings.hits_dir / "h-log"
    hit_dir.mkdir(parents=True)
    log = hit_dir / "output.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in STREAM) + "\nnot json\n")
    hit_id = _capo_hit(family, log)
    page = _client(family).get(f"/hits/{hit_id}")
    assert page.status_code == 200
    text = page.text
    for expected in (
        "Session started",
        "file_path: calc.py",
        "return a - b",
        "command: git commit",
        "fixed add",
    ):
        assert expected in text, expected
    assert "<b>calc.py</b>" not in text and "&lt;b&gt;calc.py&lt;/b&gt;" in text  # escaped


def test_logs_outside_the_hits_folder_are_never_read(family: Family, tmp_path: Path) -> None:
    outside = tmp_path / "secret.jsonl"
    outside.write_text(json.dumps(STREAM[1]) + "\n")
    page = _client(family).get(f"/hits/{_capo_hit(family, outside)}")
    assert "Log not available" in page.text and "Looking at" not in page.text


def test_agent_tick_log_shows_its_tool_calls(family: Family) -> None:
    started = now_iso()
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="consigliere", model="m", racket_id="demo", job_id=None, crew="local"
        )
        family.db.execute(
            "UPDATE hits SET status='running', started_at=? WHERE id=?", (started, hit_id)
        )
        ledger.write(
            family.db,
            "consigliere:demo",
            "tool:send_capo",
            racket_id="demo",
            detail={"args": {"job_id": "j-1", "contract": "<40 chars>"}, "status": "ok"},
        )
        ledger.write(
            family.db,
            "consigliere:demo",
            "tool:open_pr",
            racket_id="demo",
            detail={"args": {"job_id": "j-1"}, "status": "refused"},
        )
    page = _client(family).get(f"/hits/{hit_id}")
    assert "send_capo (ok)" in page.text and "open_pr (refused)" in page.text
    assert 'hx-trigger="every 3s"' in page.text  # live while running


def test_unknown_hit_is_404_and_lists_link_to_hit_pages(family: Family) -> None:
    client = _client(family)
    assert client.get("/hits/h-nope").status_code == 404
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db, role="capo", model="m", racket_id="demo", job_id=None, crew="local"
        )
    assert f'href="/hits/{hit_id}"' in client.get("/hits").text


def test_ask_the_underboss_and_get_an_answer(family: Family) -> None:
    client = _client(family)
    res = client.post(
        "/ask",
        data={"question": "What got done today?"},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert res.status_code == 303
    row = family.db.execute("SELECT id, status FROM questions").fetchone()
    assert row["status"] == "open"
    assert family.db.execute("SELECT value FROM family WHERE key='underboss_wake'").fetchone()
    assert "Waiting for the Underboss" in client.get("/").text

    with transaction(family.db):
        tick = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, tick)
    model = Script(
        call("answer_don", question_id=row["id"], text="Two jobs done on demo."),
        call("end_tick", summary="answered"),
    )
    underboss_tick(family.db, family.settings, wire_registry(), tick, model=model)
    assert "What got done today?" in model.seen[0][1].content  # the brief carries it
    assert "Two jobs done on demo." in client.get("/").text


def test_questions_get_a_template_answer_when_the_model_is_down(family: Family) -> None:
    client = _client(family)
    client.post("/ask", data={"question": "How is everything?"}, headers={"origin": BASE})
    with transaction(family.db):
        tick = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, tick)
    underboss_tick(
        family.db, family.settings, wire_registry(), tick, model=Script(ConnectionError("down"))
    )
    home = client.get("/").text
    assert "model unavailable" in home and "Morning Word" in home


def test_answer_guards(family: Family) -> None:
    with transaction(family.db):
        tick = hits_repo.create(
            family.db, role="underboss", model="scripted", racket_id=None, job_id=None, crew="local"
        )
        hits_repo.claim_start(family.db, tick)
    model = Script(
        call("answer_don", question_id="q-missing", text="x"), call("end_tick", summary="s")
    )
    underboss_tick(family.db, family.settings, wire_registry(), tick, model=model)
    assert [str(m.content) for m in model.seen[-1] if m.type == "tool"][0].startswith("refused")
    empty = _client(family).post("/ask", data={"question": "  "}, headers={"origin": BASE})
    assert empty.status_code >= 400
