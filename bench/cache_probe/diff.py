"""Diff consecutive /v1/messages bodies: what changed in the part already sent? (issue #35)

Usage: python diff.py RUN_DIR/req
"""

from __future__ import annotations

import difflib
import json
import sys
from pathlib import Path


def canon(x: object) -> str:
    return json.dumps(x, sort_keys=False, ensure_ascii=False)


def flat(body: dict) -> list[str]:
    """Serialise a request into lines in prompt order: system, tools, messages."""
    out: list[str] = []
    for k in sorted(k for k in body if k not in ("system", "tools", "messages")):
        out.append(f"[top] {k} = {canon(body[k])[:300]}")
    sysb = body.get("system")
    if isinstance(sysb, str):
        sysb = [{"type": "text", "text": sysb}]
    for i, b in enumerate(sysb or []):
        out.append(f"[system {i}] {canon(b)}")
    for t in body.get("tools") or []:
        out.append(f"[tool {t.get('name')}] {canon(t)}")
    for i, m in enumerate(body.get("messages") or []):
        content = m["content"]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for j, c in enumerate(content):
            out.append(f"[msg {i}.{j} {m['role']}] {canon(c)}")
    return out


def main() -> None:
    d = Path(sys.argv[1])
    files = sorted(p for p in d.glob("*.json") if "meta" not in p.name)
    prev: list[str] | None = None
    for p in files:
        body = json.loads(p.read_text())
        lines = flat(body)
        n_msgs = len(body.get("messages") or [])
        print(
            f"=== {p.name}: model={body.get('model')} msgs={n_msgs} "
            f"tools={len(body.get('tools') or [])} system={len(body.get('system') or [])} "
            f"max_tokens={body.get('max_tokens')} thinking={body.get('thinking')}"
        )
        if prev is not None:
            sm = difflib.SequenceMatcher(a=prev, b=lines, autojunk=False)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "equal":
                    continue
                for line in prev[i1:i2]:
                    print(f"  - {line[:700]}")
                for line in lines[j1:j2]:
                    print(f"  + {line[:700]}")
        prev = lines


if __name__ == "__main__":
    main()
