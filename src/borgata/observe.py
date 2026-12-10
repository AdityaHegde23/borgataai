"""One queryable trace for the ear and the model.

Each line of ``<data_dir>/logs/trace.jsonl`` is one JSON object. Names and
``gen_ai.*`` attributes follow the OpenTelemetry GenAI semantic conventions,
so a line can be filtered with ``jq``::

    jq 'select(.name=="chat")' trace.jsonl
    jq 'select(.name|startswith("ear."))' trace.jsonl

The line records the model, the route, the tool name, the duration and the
token counts. It does not record prompts, tool arguments, transcripts or audio.
"""

from __future__ import annotations

import fcntl
import json
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any

_file: Path | None = None
_turn: ContextVar[dict[str, str] | None] = ContextVar("borgata_turn", default=None)


def configure(data_dir: Path) -> None:
    """Append traces under ``data_dir/logs``. Safe to call more than once."""
    global _file
    path = trace_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    _file = path


def bind(*, hit_id: str, role: str, route: str, model: str, provider: str) -> None:
    """One model turn. Later records on this task carry these fields."""
    _turn.set(
        {
            "trace_id": uuid.uuid4().hex,
            "borgata.hit_id": hit_id,
            "borgata.role": role,
            "borgata.route": route,
            "gen_ai.request.model": model,
            "gen_ai.provider.name": provider,
        }
    )


def begin_agent(
    data_dir: Path,
    *,
    hit_id: str,
    role: str,
    kind: str,
    local_model: str,
    claude_model: str,
    api_model: str,
) -> None:
    """Stamp this turn. ``kind`` is local, claude_code, api, or scripted."""
    if kind == "api":
        route, model, provider = "api", api_model, "anthropic"
    elif kind == "claude_code":
        route, model, provider = "claude_code", claude_model, "anthropic"
    elif kind == "scripted":
        route, model, provider = "scripted", "scripted", "test"
    else:
        route, model, provider = "local", local_model, "ollama"
    begin_turn(data_dir, hit_id=hit_id, role=role, route=route, model=model, provider=provider)


def begin_turn(
    data_dir: Path, *, hit_id: str, role: str, route: str, model: str, provider: str
) -> None:
    """Open the trace file and stamp every later record in this process task."""
    configure(data_dir)
    bind(hit_id=hit_id, role=role, route=route, model=model, provider=provider)


def tag(**attributes: str) -> None:
    """Add attributes to every later record of the current turn (e.g. the question id)."""
    current = _turn.get()
    if current is not None:
        _turn.set({**current, **attributes})


def trace_file(data_dir: Path) -> Path:
    return data_dir / "logs" / "trace.jsonl"


def record(name: str, duration_ms: float, **attributes: Any) -> None:
    """Append one span. ``time`` is when it ended, to the millisecond. No-op until configured."""
    if _file is None:
        return
    attrs = {k: v for k, v in {**(_turn.get() or {}), **attributes}.items() if v is not None}
    now = time.time()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now * 1000) % 1000:03d}Z"
    line = json.dumps(
        {
            "time": stamp,
            "trace_id": attrs.pop("trace_id", ""),
            "span_id": uuid.uuid4().hex[:16],
            "name": name,
            "duration_ms": round(duration_ms, 1),
            "attributes": attrs,
        },
        default=str,
    )
    try:
        with _file.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(line + "\n")
            handle.flush()
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        return
