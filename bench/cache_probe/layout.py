"""Print the size of each part of a request, with an estimated token offset (issue #35).

Usage: python layout.py REQ.json TOTAL_TOKENS
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def size(x: object) -> int:
    return len(x) if isinstance(x, str) else len(json.dumps(x, ensure_ascii=False))


def text_of(c: object) -> str:
    if isinstance(c, str):
        return c
    return "".join(
        x.get("text") or x.get("thinking") or json.dumps(x.get("input") or x.get("content") or "")
        for x in c  # type: ignore[union-attr]
    )


def main() -> None:
    a = json.loads(Path(sys.argv[1]).read_text())
    total_tok = int(sys.argv[2])
    parts: list[tuple[str, int]] = []
    system = a["system"] if isinstance(a["system"], list) else [{"text": a["system"]}]
    for i, s in enumerate(system):
        parts.append((f"system{i}", len(s["text"])))
    parts.append(("tools", sum(size(t) for t in a["tools"])))
    for i, m in enumerate(a["messages"]):
        parts.append((f"msg{i} {m['role']}", len(text_of(m["content"]))))
    tot = sum(p[1] for p in parts)
    cum = 0
    for n, ln in parts:
        cum += ln
        print(f"{n:15} {ln:7} cum={cum:7} ~tok_end={cum / tot * total_tok:8.0f}")
    print({k: v for k, v in a.items() if k not in ("system", "tools", "messages")})
    for i, s in enumerate(system):
        print(i, s["text"][:160].replace("\n", " | "), s.get("cache_control"))


if __name__ == "__main__":
    main()
