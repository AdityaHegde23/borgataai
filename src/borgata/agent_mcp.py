"""Borgata's agent tools as an MCP server, for agent ticks that run on Claude Code (D-049).

`python -m borgata.agent_mcp <role> <hit-id> --settings-json J` speaks MCP (JSON-RPC 2.0, one
message per line) on stdin/stdout. It builds the same `ShellSpec` the LangGraph shell uses,
bound to that one hit (and, for a Consigliere, that one racket), and handles every call the
way the shell's tools node does: arguments validated, guards enforced in the tool code,
refusals returned as text, every call ledgered, the step budget counted, news appended.

Nothing here decides anything a guard doesn't already decide; Claude Code only replaces the
model loop. Tools never take a racket id, so a session can't reach another racket.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import structlog
from pydantic import ValidationError

from borgata import log, observe
from borgata.agentshell import ShellSpec, redact
from borgata.config import Settings, load_settings
from borgata.db.connection import connect

logger = structlog.get_logger(__name__)
PROTOCOL = "2025-06-18"
END_FILE = "agent_end.json"


def build_spec(role: str, hit_id: str, settings: Settings) -> ShellSpec:
    from borgata.plugins.registry import get_registry

    conn = connect(settings.db_path)
    if role == "consigliere":
        from borgata.consigliere.runner import tick_context
        from borgata.consigliere.shell import make_spec as consigliere_spec

        ctx = tick_context(conn, settings, get_registry(), hit_id)
        ctx.no_pause = True  # nothing can wait inside a Claude Code session: ask and carry on
        return consigliere_spec(ctx)
    if role == "underboss":
        from borgata.underboss.agent.runner import underboss_context
        from borgata.underboss.agent.shell import make_spec as underboss_spec

        return underboss_spec(underboss_context(conn, settings, get_registry(), hit_id))
    if role == "audience":
        from borgata.audience.turn.runner import audience_context
        from borgata.audience.turn.shell import make_spec as audience_spec

        return audience_spec(audience_context(conn, settings, get_registry(), hit_id))
    raise SystemExit(f"unknown role {role!r}")


class Server:
    def __init__(self, spec: ShellSpec, end_file: Path) -> None:
        self.spec = spec
        self.end_file = end_file

    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # a notification (e.g. notifications/initialized)
            return None
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "borgata", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": [self._schema(t) for t in self.spec.tools.values()]}
        elif method == "tools/call":
            params = msg.get("params") or {}
            text, error = self.call(str(params.get("name")), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": error}
        elif method == "ping":
            result = {}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no method"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        spec = self.spec
        tool = spec.tools.get(name)
        if tool is None:
            return f"unknown tool {name!r}", True
        if name != "end_tick" and (reason := spec.budget.exhausted()) is not None:
            return f"refused: {reason}. Call end_tick now with a short summary.", True
        call_id = str(uuid.uuid4())
        spec.set_call_id(call_id)
        status, error = "ok", False
        started = time.perf_counter()
        try:
            text = tool.fn(spec.ctx, tool.args.model_validate(args))
        except ValidationError as exc:
            status, error, text = "refused", True, f"bad arguments: {exc.errors()[:3]}"
        except spec.refusals as exc:
            status, error, text = "refused", True, f"refused: {exc}"
        except Exception as exc:  # a tool bug must not kill the session
            logger.exception("tool_failed", tool=name)
            status, error, text = "error", True, f"error: {exc}"
        observe.record(
            "execute_tool",
            (time.perf_counter() - started) * 1000,
            **{
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": name,
                "borgata.tool.status": status,
            },
        )
        spec.budget.used_steps += 1
        spec.ledger(f"tool:{name}", {"args": redact(args), "status": status})
        if name == "end_tick":
            self.end_file.write_text(json.dumps({"summary": str(args.get("summary", ""))[:500]}))
        elif spec.news is not None:
            try:
                if extra := spec.news():
                    text = f"{text}\n\n--- Meanwhile ---\n{extra}"
            except Exception:
                logger.exception("agent_news_failed")
        return text, error

    @staticmethod
    def _schema(tool: Any) -> dict[str, Any]:
        fn = tool.schema()["function"]
        return {
            "name": fn["name"],
            "description": fn["description"],
            "inputSchema": fn["parameters"],
        }


def serve(server: Server) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = server.handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="borgata-agent-mcp")
    parser.add_argument("role", choices=["consigliere", "underboss", "audience"])
    parser.add_argument("hit_id")
    parser.add_argument("--settings-json", default=None)
    args = parser.parse_args(argv)
    log.configure()  # logs go to stderr; stdout carries the protocol
    settings = (
        Settings.model_validate_json(args.settings_json) if args.settings_json else load_settings()
    )
    observe.begin_agent(
        settings.data_dir,
        hit_id=args.hit_id,
        role=args.role,
        kind="claude_code",
        local_model=settings.crews.local.model,
        claude_model=settings.crews.claude.model,
        api_model=settings.crews.claude.api_model,
    )
    spec = build_spec(args.role, args.hit_id, settings)
    serve(Server(spec, settings.hits_dir / args.hit_id / END_FILE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
