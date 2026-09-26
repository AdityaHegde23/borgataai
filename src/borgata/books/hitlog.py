"""A hit's log for the Books (#55): Capo hits as a readable timeline of their stream-json
output; agent ticks as their ledgered tool calls. Read-only; files only from the hits folder.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_EVENTS = 400
TEXT_CAP = 2000
RESULT_CAP = 1500


@dataclass
class Entry:
    kind: str  # text | tool | result | error | note | done
    title: str
    body: str = ""


@dataclass
class HitLog:
    entries: list[Entry] = field(default_factory=list)
    truncated: bool = False
    source: str = ""


def _clip(text: str, cap: int) -> str:
    return text if len(text) <= cap else text[:cap] + f"\n… ({len(text) - cap} more chars)"


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def capo_log(log_path: str | None, hits_dir: Path) -> HitLog:
    """Parse a Capo hit's stream-json output into entries. Never follows paths outside
    `hits_dir` (the hits table is trusted, but the Books stay defensive)."""
    out = HitLog()
    if not log_path:
        out.entries.append(Entry("note", "No log yet", "The hit hasn't started writing."))
        return out
    path = Path(log_path)
    if not _inside(path, hits_dir) or not path.is_file():
        out.entries.append(Entry("note", "Log not available", str(path.name)))
        return out
    out.source = path.name
    for line in path.read_text(errors="replace").splitlines():
        if len(out.entries) >= MAX_EVENTS:
            out.truncated = True
            break
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            out.entries += _entries(event)
    return out


def _entries(event: dict[str, Any]) -> list[Entry]:
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        return [Entry("note", "Session started", f"model {event.get('model', '?')}")]
    if kind == "assistant":
        found: list[Entry] = []
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") == "text" and str(block.get("text", "")).strip():
                found.append(Entry("text", "Capo", _clip(str(block["text"]), TEXT_CAP)))
            elif block.get("type") == "tool_use":
                found.append(
                    Entry(
                        "tool",
                        str(block.get("name", "tool")),
                        _clip(_tool_input(block.get("input")), TEXT_CAP),
                    )
                )
        return found
    if kind == "user":
        found = []
        for block in (event.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                body = block.get("content")
                if isinstance(body, list):
                    body = "\n".join(str(b.get("text", "")) for b in body if isinstance(b, dict))
                title = "Tool error" if block.get("is_error") else "Tool result"
                kind_ = "error" if block.get("is_error") else "result"
                found.append(Entry(kind_, title, _clip(str(body or ""), RESULT_CAP)))
        return found
    if kind == "result":
        summary = (event.get("structured_output") or {}).get("summary") or event.get("result")
        return [
            Entry(
                "done",
                f"Finished: {event.get('subtype', '?')}",
                _clip(str(summary or ""), TEXT_CAP),
            )
        ]
    return []


def _tool_input(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("command", "file_path", "pattern", "path", "description"):
            if key in value:
                return f"{key}: {value[key]}"
    return json.dumps(value, ensure_ascii=False)[:TEXT_CAP]


def tick_log(conn: sqlite3.Connection, hit: sqlite3.Row) -> HitLog:
    """An agent tick: its ledgered tool calls between the tick's start and end."""
    out = HitLog(source="ledger")
    actor = f"consigliere:{hit['racket_id']}" if hit["role"] == "consigliere" else "underboss_agent"
    rows = conn.execute(
        "SELECT ts, action, detail FROM ledger WHERE actor = ? AND ts >= ? AND ts <= ? "
        "ORDER BY id LIMIT ?",
        (actor, hit["started_at"] or "", hit["ended_at"] or "9999", MAX_EVENTS),
    ).fetchall()
    for r in rows:
        detail = json.loads(r["detail"]) if r["detail"] else {}
        name = str(r["action"])
        if name.startswith("tool:"):
            status = detail.get("status", "ok")
            args = json.dumps(detail.get("args", {}), ensure_ascii=False)
            out.entries.append(
                Entry(
                    "error" if status != "ok" else "tool",
                    f"{name.removeprefix('tool:')} ({status})",
                    _clip(args, TEXT_CAP),
                )
            )
        else:
            out.entries.append(
                Entry("note", name, _clip(json.dumps(detail, ensure_ascii=False), TEXT_CAP))
            )
    if not out.entries:
        out.entries.append(Entry("note", "No tool calls recorded for this tick"))
    return out
