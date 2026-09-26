"""The benchmark's front: records PRs in the run folder. A replay never pushes anywhere."""

from __future__ import annotations

import json
import os
from pathlib import Path

from borgata.plugins.protocols import PrState

PRS_FILE_ENV = "BORGATA_BENCH_PRS"


class BenchFront:
    name = "bench"

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        path = Path(os.environ.get(PRS_FILE_ENV, str(repo / ".." / "prs.jsonl")))
        with path.open("a") as out:
            out.write(
                json.dumps({"repo": str(repo), "branch": branch, "base": base, "title": title})
                + "\n"
            )
        return f"bench://{branch}"

    def pr_state(self, pr_url: str) -> PrState:
        return PrState("open")
