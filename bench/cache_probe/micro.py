"""Micro-probe Ollama's rendering: does turn 2 keep turn 1's prompt as a prefix? (issue #35)

Sends pairs of small /v1/messages requests straight to Ollama (max_tokens=1) and reads the
LCP from llama.cpp's `checking sim = x (LCP/len)` log line.

Usage: python micro.py [VARIANT ...]
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

LOG = Path("/opt/homebrew/var/log/ollama.log")
URL = "http://127.0.0.1:11434/v1/messages"
MODEL = "qwen3.8:27b"
PAD = " ".join(f"word{i}" for i in range(600))  # ~1.5k tokens so checkpoints get made

TOOL = {
    "name": "Read",
    "description": "Read a file.",
    "input_schema": {
        "type": "object",
        "properties": {"file_path": {"type": "string"}},
        "required": ["file_path"],
    },
}


def post(body: dict[str, Any]) -> None:
    req = urllib.request.Request(
        URL,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", "x-api-key": "ollama"},
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        r.read()


def sim_lines(start: int) -> list[str]:
    lines = LOG.read_text(errors="replace").splitlines()[start:]
    return [ln for ln in lines if "checking sim" in ln or "checkpoint" in ln or "forcing" in ln]


def nlines() -> int:
    return LOG.read_text(errors="replace").count("\n")


def u(text: str) -> dict[str, Any]:
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def s(text: str) -> dict[str, Any]:
    return {"role": "system", "content": [{"type": "text", "text": text}]}


ASSIST = {
    "role": "assistant",
    "content": [
        {"type": "thinking", "thinking": "I should read the file first.", "signature": ""},
        {"type": "tool_use", "id": "call_1", "name": "Read", "input": {"file_path": "/x/calc.py"}},
    ],
}
ASSIST_NOTHINK = {"role": "assistant", "content": [ASSIST["content"][1]]}
RESULT = {
    "role": "user",
    "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "def add(a,b): ..."}],
}
RESULT_REMINDER = {
    "role": "user",
    "content": [
        {"type": "tool_result", "tool_use_id": "call_1", "content": "def add(a,b): ..."},
        {"type": "text", "text": "<system-reminder>note</system-reminder>"},
    ],
}

# name -> (turn-1 messages, turn-2 messages)
VARIANTS: dict[str, tuple[list[Any], list[Any]]] = {
    "plain": ([u(PAD)], [u(PAD), ASSIST, RESULT]),
    "plain_nothink": ([u(PAD)], [u(PAD), ASSIST_NOTHINK, RESULT]),
    "sys_after_user": (
        [u(PAD), s("# Environment\ncwd /x")],
        [u(PAD), s("# Environment\ncwd /x"), ASSIST, RESULT, s("<total_tokens>9</total_tokens>")],
    ),
    "sys_after_user_nothink": (
        [u(PAD), s("# Environment\ncwd /x")],
        [u(PAD), s("# Environment\ncwd /x"), ASSIST_NOTHINK, RESULT, s("<t>9</t>")],
    ),
    "sys_tail_only": (
        [u(PAD), ASSIST, RESULT, s("<t>9</t>")],
        [u(PAD), ASSIST, RESULT, s("<t>9</t>"), ASSIST, RESULT, s("<t>8</t>")],
    ),
    "reminder_in_user": (
        [u(PAD + "\n<system-reminder>env</system-reminder>")],
        [u(PAD + "\n<system-reminder>env</system-reminder>"), ASSIST, RESULT_REMINDER],
    ),
}


def run(name: str, thinking: bool) -> None:
    first, second = VARIANTS[name]
    base: dict[str, Any] = {
        "model": MODEL,
        "max_tokens": 1,
        "system": [{"type": "text", "text": f"You are a probe {name} {time.time()}."}],
        "tools": [TOOL],
        "stream": False,
    }
    if not thinking:
        base["thinking"] = {"type": "disabled"}
    start = nlines()
    post({**base, "messages": first})
    mid = nlines()
    post({**base, "messages": second})
    time.sleep(0.3)
    one = [ln for ln in sim_lines(start)[: len(sim_lines(start)) - len(sim_lines(mid))]]
    two = sim_lines(mid)

    def lens(lines: list[str]) -> str:
        out = []
        for ln in lines:
            m = re.search(r"checking sim = [\d.]+ \((\d+)/(\d+)\)", ln)
            if m:
                out.append(f"lcp={m.group(1)}/len={m.group(2)}")
            m = re.search(r"checking checkpoint with \[(\d+), \d+\] against (\d+)", ln)
            if m:
                out.append(f"ckpt {m.group(1)} vs {m.group(2)}")
            if "restored context" in ln:
                out.append("RESTORED")
            if "forcing full" in ln:
                out.append("FORCED")
            m = re.search(r"created context checkpoint \d+ of \d+ \(pos_min = (\d+)", ln)
            if m:
                out.append(f"made@{m.group(1)}")
        return " ".join(out)

    print(f"{name:26} think={thinking!s:5} | t1: {lens(one)} | t2: {lens(two)}")


def main() -> None:
    names = sys.argv[1:] or list(VARIANTS)
    for n in names:
        for th in (True, False):
            run(n, th)


if __name__ == "__main__":
    main()
