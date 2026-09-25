"""Screen launch variants against the fake upstream: which ones send role=system messages? (#35)

Usage: python screen.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

VARIANTS: dict[str, list[str]] = {
    "base": [],
    "no_task_todo": ["--drop-tool", "Task", "--drop-tool", "TodoWrite"],
    "no_schema": ["--drop=--json-schema"],
    "json_out": ["--drop=--output-format", "--", "--output-format", "json"],
    "no_append": ["--drop=--append-system-prompt"],
    "no_add_dir": ["--drop=--add-dir"],
    "setting_src_empty": ["--drop=--setting-sources", "--", "--setting-sources", ""],
    "exclude_dynamic": ["--", "--exclude-dynamic-system-prompt-sections"],
    "nonessential": ["--env", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1"],
    "no_caching": ["--env", "DISABLE_PROMPT_CACHING=1"],
    "think0": ["--env", "MAX_THINKING_TOKENS=0"],
    "bare": ["--", "--bare"],
    "caps_off": ["--env", "CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system"],
    "caps_off_model": ["--env", "CLAUDE_CODE_MODEL_CAPABILITIES=qwen3.8:27b=-mid_conv_system"],
    "tt_off": ["--env", "CLAUDE_CODE_TOTAL_TOKENS_REMINDER=off"],
    "caps_tt_off": [
        "--env",
        "CLAUDE_CODE_MODEL_CAPABILITIES=qwen3.8:27b=-mid_conv_system",
        "--env",
        "CLAUDE_CODE_TOTAL_TOKENS_REMINDER=off",
    ],
    "tools_named": [
        "--env",
        "CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system",
        "--",
        "--tools",
        "Read,Edit,Write,Glob,Grep,Bash,TodoWrite,Task",
    ],
    "tools_list": [
        "--env",
        "CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system",
        "--",
        "--tools",
        "Read",
        "Edit",
        "Write",
        "Glob",
        "Grep",
        "Bash",
    ],
    "earlier_probe": [
        "--drop=--output-format",
        "--drop=--setting-sources",
        "--drop=--add-dir",
        "--drop=--append-system-prompt",
        "--drop-tool",
        "Task",
        "--drop-tool",
        "TodoWrite",
        "--",
        "--output-format",
        "json",
        "--setting-sources",
        "",
    ],
}


def describe(req_dir: Path) -> str:
    out = []
    for p in sorted(req_dir.glob("*v1_messages.json")):
        body = json.loads(p.read_text())
        sys_msgs = []
        for m in body.get("messages", []):
            if m["role"] == "system":
                c = m["content"]
                text = c if isinstance(c, str) else "".join(x.get("text", "") for x in c)
                sys_msgs.append("env" if text.startswith("# Environment") else text[:14])
        names = ",".join(t.get("name", "?") for t in body.get("tools") or [])
        out.append(f"{len(body.get('tools') or [])}t sys={sys_msgs} [{names[:160]}]")
    return " | ".join(out)


def main() -> None:
    names = sys.argv[1:] or list(VARIANTS)
    for name in names:
        label = f"scr_{name}"
        subprocess.run(
            [
                sys.executable,
                str(HERE / "run.py"),
                label,
                "--fake",
                "--max-requests",
                "4",
                "--timeout",
                "60",
                *VARIANTS[name],
            ],
            capture_output=True,
            check=False,
        )
        print(f"{name:18} {describe(HERE / 'runs' / label / 'req')}")


if __name__ == "__main__":
    main()
