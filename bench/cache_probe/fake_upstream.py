"""Fake Anthropic /v1/messages server with canned SSE replies, for cheap flag screening (#35).

Turn 1 answers with a Glob tool_use, turn 2 with a Read, later turns with StructuredOutput
(or text if that tool isn't offered). Saves each body to OUT_DIR/NNN.json.

Usage: python fake_upstream.py OUT_DIR [--port 11436]
"""

from __future__ import annotations

import argparse
import itertools
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

_n = itertools.count(1)


def events(msg_id: str, blocks: list[dict[str, Any]], stop: str) -> list[tuple[str, Any]]:
    ev: list[tuple[str, Any]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": msg_id,
                    "type": "message",
                    "role": "assistant",
                    "model": "fake",
                    "content": [],
                    "stop_reason": None,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                },
            },
        )
    ]
    for i, b in enumerate(blocks):
        if b["type"] == "text":
            ev.append(
                (
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": i,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            )
            ev.append(
                (
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": i,
                        "delta": {"type": "text_delta", "text": b["text"]},
                    },
                )
            )
        else:
            ev.append(
                (
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": i,
                        "content_block": {
                            "type": "tool_use",
                            "id": b["id"],
                            "name": b["name"],
                            "input": {},
                        },
                    },
                )
            )
            ev.append(
                (
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": i,
                        "delta": {
                            "type": "input_json_delta",
                            "partial_json": json.dumps(b["input"]),
                        },
                    },
                )
            )
        ev.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    ev.append(
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop},
                "usage": {"output_tokens": 5},
            },
        )
    )
    ev.append(("message_stop", {"type": "message_stop"}))
    return ev


def reply(body: dict[str, Any], idx: int) -> tuple[list[dict[str, Any]], str]:
    turns = sum(1 for m in body.get("messages", []) if m["role"] == "assistant")
    tools = {t.get("name") for t in body.get("tools") or []}
    if turns == 0:
        return [
            {"type": "tool_use", "id": f"t{idx}", "name": "Glob", "input": {"pattern": "*.py"}}
        ], "tool_use"
    if turns == 1:
        return [
            {"type": "tool_use", "id": f"t{idx}", "name": "Read", "input": {"file_path": "calc.py"}}
        ], "tool_use"
    if "StructuredOutput" in tools:
        return [
            {
                "type": "tool_use",
                "id": f"t{idx}",
                "name": "StructuredOutput",
                "input": {"status": "done", "summary": "ok", "learnings": []},
            }
        ], "tool_use"
    return [{"type": "text", "text": "done"}], "end_turn"


def make(out: Path) -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

        def do_POST(self) -> None:
            n = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(n)
            idx = next(_n)
            path = self.path.split("?")[0].strip("/").replace("/", "_")
            (out / f"{idx:03d}-{path}.json").write_bytes(raw)
            if "count_tokens" in self.path:
                data = json.dumps({"input_tokens": 100}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            body = json.loads(raw)
            blocks, stop = reply(body, idx)
            payload = b"".join(
                f"event: {e}\ndata: {json.dumps(d)}\n\n".encode()
                for e, d in events(f"msg_{idx}", blocks, stop)
            )
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return H


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--port", type=int, default=11436)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), make(out)).serve_forever()


if __name__ == "__main__":
    main()
