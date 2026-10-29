"""Web research for overnight Capos: `uv run python scripts/research.py search|read <arg>`.

Uses Borgata's own lookup (`borgata.websearch`), so a hit on the local crew can
search without Claude Code's server-side WebSearch tool. The query leaves this machine.
"""

from __future__ import annotations

import json
import sys

from borgata.websearch import WebSearchError, read_url, search


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("search", "read"):
        print("usage: research.py search '<query>' | read <https-url>", file=sys.stderr)
        return 2
    verb, arg = argv
    try:
        if verb == "search":
            print(json.dumps(search(arg, limit=8), indent=2))
        else:
            print(read_url(arg, limit=12000))
    except WebSearchError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
