"""Traces are one JSON object per line, and they do not keep what was said."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from borgata import observe
from borgata.audience.ear.loop import EarState, tick
from tests.conftest import Family


class _Hearing:
    def listen(self, *, addressed: bool) -> str | None:
        return "what's blocked"


class _Mouth:
    def speak(self, text: str) -> None:
        return None


def test_a_turn_is_one_queryable_line(tmp_path) -> None:
    observe.begin_agent(
        tmp_path,
        hit_id="h-1",
        role="audience",
        kind="local",
        local_model="qwen3.8:27b",
        claude_model="opus",
        api_model="claude-opus-5-5",
    )
    observe.record(
        "chat",
        12.5,
        **{"gen_ai.operation.name": "chat", "gen_ai.usage.input_tokens": 3},
    )
    line = json.loads((tmp_path / "logs" / "trace.jsonl").read_text().strip())
    assert line["name"] == "chat"
    assert line["attributes"]["gen_ai.request.model"] == "qwen3.8:27b"
    assert line["attributes"]["gen_ai.provider.name"] == "ollama"
    assert line["attributes"]["borgata.route"] == "local"
    assert line["trace_id"]


def test_the_ear_logs_the_phase_and_not_the_words(family: Family) -> None:
    observe.configure(family.settings.data_dir)
    tick(family.db, family.settings, _Hearing(), _Mouth(), EarState(), datetime.now(UTC))
    text = (family.settings.data_dir / "logs" / "trace.jsonl").read_text()
    assert "ear.heard" in text and "ear.phase" in text
    assert "what's blocked" not in text
