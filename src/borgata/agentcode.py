"""Run one agent tick (Consigliere or Underboss) on Claude Code, on Don's plan (D-049).

`claude -p` gets exactly Borgata's prompt (`--system-prompt`, replacing Claude Code's own),
no built-in tools at all (`--tools ""`), and only Borgata's tools through the MCP server in
`borgata.agent_mcp`, which enforces every guard in code. The environment is the Claude
crew's allowlist, so no local-crew or API variables leak in. Never
`--dangerously-skip-permissions`: the only tools allowed are Borgata's own.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import structlog

from borgata import observe
from borgata.agent_mcp import END_FILE
from borgata.config import Settings
from borgata.plugins.protocols import Crew

log = structlog.get_logger(__name__)
MCP_FILE = "agent_mcp.json"
CLOSING = (
    "\n\nWork only through your tools (they are your only way to act). When you're done, or "
    "nothing more is worth doing this tick, call end_tick with a short summary."
)


@dataclass(frozen=True)
class CodeResult:
    ok: bool
    summary: str
    detail: dict[str, Any]


def run(
    settings: Settings,
    *,
    role: str,
    hit_id: str,
    system_prompt: str,
    brief: str,
    timeout_s: float,
) -> CodeResult:
    hit_dir = settings.hits_dir / hit_id
    hit_dir.mkdir(parents=True, exist_ok=True)
    (hit_dir / END_FILE).unlink(missing_ok=True)
    mcp = hit_dir / MCP_FILE
    mcp.write_text(json.dumps(mcp_config(settings, role, hit_id)))
    from borgata.plugins.registry import get_registry

    crew = cast(Crew, get_registry().get("crews", "claude"))  # its env allowlist
    argv = [
        settings.claude_bin,
        "-p",
        "--output-format",
        "json",
        "--model",
        settings.crews.claude.model,
        "--system-prompt",
        system_prompt,
        "--tools",
        "",
        "--mcp-config",
        str(mcp),
        "--strict-mcp-config",
        "--allowedTools",
        "mcp__borgata",
        "--setting-sources",
        "project",
        "--no-session-persistence",
    ]
    started = time.perf_counter()
    try:
        out = subprocess.run(
            argv,
            input=brief + CLOSING,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=hit_dir,
            env=crew.build_env(),
        )
    except FileNotFoundError:
        return CodeResult(False, "", {"error": f"{settings.claude_bin!r} not found"})
    except subprocess.TimeoutExpired:
        return CodeResult(False, "", {"error": f"timed out after {timeout_s:.0f}s"})
    finally:
        mcp.unlink(missing_ok=True)
    result = _parse(out.stdout)
    detail = {
        "exit": out.returncode,
        "turns": result.get("num_turns"),
        "usage": result.get("usage"),
        "cost_usd": result.get("total_cost_usd"),
        "error": (out.stderr or "")[-500:] if out.returncode else None,
    }
    end = hit_dir / END_FILE
    summary = ""
    if end.is_file():
        summary = str(json.loads(end.read_text()).get("summary") or "")
    ok = out.returncode == 0 and not result.get("is_error")
    if not summary:
        summary = str(result.get("result") or "")[:500]
    raw_usage = result.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    observe.record(
        "chat",
        (time.perf_counter() - started) * 1000,
        **{
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": settings.crews.claude.model,
            "gen_ai.provider.name": "anthropic",
            "borgata.role": role,
            "borgata.hit_id": hit_id,
            "borgata.route": "claude_code",
            "borgata.exit": out.returncode,
            "gen_ai.usage.input_tokens": usage.get("input_tokens"),
            "gen_ai.usage.output_tokens": usage.get("output_tokens"),
        },
    )
    log.info("agent_code_tick", role=role, hit=hit_id, ok=ok, turns=detail["turns"])
    return CodeResult(ok, summary, detail)


def mcp_config(settings: Settings, role: str, hit_id: str) -> dict[str, Any]:
    args = ["-m", "borgata.agent_mcp", role, hit_id, "--settings-json", settings.model_dump_json()]
    return {"mcpServers": {"borgata": {"type": "stdio", "command": sys.executable, "args": args}}}


def _parse(stdout: str) -> dict[str, Any]:
    for line in reversed(stdout.strip().splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def label(settings: Settings) -> str:
    return f"{settings.crews.claude.model} (Claude Code)"


def available(settings: Settings) -> bool:
    import shutil

    return shutil.which(settings.claude_bin) is not None or Path(settings.claude_bin).is_file()
