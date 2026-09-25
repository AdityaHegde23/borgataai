#!/usr/bin/env python3
"""A stand-in for the `claude` CLI in tests. Never calls a model.

Reads its mode from $HOME/.fake-claude/mode (success | error | garbage | sleep | api_error |
no_structured) and appends one JSON line per call to $HOME/.fake-claude/calls.jsonl with argv,
env, cwd and stdin. Speaks stream-json: an init event, an optional rate_limit_event (from
$HOME/.fake-claude/rate, a JSON rate_limit_info), then the result event. In success mode it
edits a file, commits it, and tries (and should fail) to write into every --add-dir folder.
"""

import json
import os
import pathlib
import subprocess
import sys
import time

state = pathlib.Path(os.environ["HOME"]) / ".fake-claude"
mode = (state / "mode").read_text().strip() if (state / "mode").exists() else "success"
prompt = sys.stdin.read()
argv = sys.argv[1:]

mcp_servers = None
for i, arg in enumerate(argv):
    if arg == "--mcp-config":
        cfg = pathlib.Path(argv[i + 1])
        mcp_servers = {
            "servers": sorted(json.loads(cfg.read_text())["mcpServers"]),
            "mode": oct(cfg.stat().st_mode & 0o777),
        }

add_dir_writes = []
for i, arg in enumerate(argv):
    if arg == "--add-dir":
        target = pathlib.Path(argv[i + 1]) / "wiki" / "capo-was-here.md"
        try:
            target.write_text("oops")
            add_dir_writes.append("written")
        except OSError:
            add_dir_writes.append("refused")

with (state / "calls.jsonl").open("a") as f:
    f.write(
        json.dumps(
            {
                "argv": argv,
                "env": dict(os.environ),
                "cwd": os.getcwd(),
                "stdin": prompt,
                "add_dir_writes": add_dir_writes,
                "mcp": mcp_servers,
            }
        )
        + "\n"
    )


def emit(event):
    print(json.dumps(event), flush=True)


emit({"type": "system", "subtype": "init", "session_id": "sess-123"})
if (state / "rate").exists():
    emit({"type": "rate_limit_event", "rate_limit_info": json.loads((state / "rate").read_text())})
if mode == "sleep":
    time.sleep(60)
if mode == "garbage":
    print("this is not json")
    sys.exit(0)
if mode == "api_error":  # what a local model that runs out of output tokens looks like
    print(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "terminal_reason": "api_error",
                "result": "API Error: exceeded 32000",
            }
        )
    )
    sys.exit(0)
if mode == "no_structured":
    emit({"type": "result", "subtype": "success", "is_error": False, "result": "ok"})
    sys.exit(0)
if mode == "error":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True})
    sys.exit(1)

out = pathlib.Path("capo_output.txt")
out.write_text((out.read_text() if out.exists() else "") + "work\n")  # a fresh change each call
git = ["git", "-c", "user.name=capo", "-c", "user.email=capo@example.com"]
subprocess.run([*git, "add", "capo_output.txt"], check=True)
message = "did some stuff" if mode == "badcommit" else "feat: do the job"
subprocess.run([*git, "commit", "-q", "-m", message], check=True)
emit(
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": "sess-123",
        "total_cost_usd": 1.23,
        "num_turns": 3,
        "duration_ms": 1000,
        "result": "done",
        "usage": {
            "input_tokens": 100,
            "cache_creation_input_tokens": 10,
            "cache_read_input_tokens": 1000,
            "output_tokens": 50,
        },
        "permission_denials": [],
        "structured_output": {
            "status": "done",
            "summary": "did the job",
            "learnings": ["tests live in tests/"],
        },
    }
)
