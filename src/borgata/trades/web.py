"""The `web` trade: the repo's own package.json scripts (§5, §11).

Vetting runs whichever of `lint`, `typecheck`, `test` and `build` the root package.json
defines, with pnpm or yarn when their lockfile is present (npm otherwise). A turf is a fresh
worktree without `node_modules`, so a frozen install from the lockfile runs first when there
is one. Scripts run with `CI=true` so test runners don't start in watch mode. Changes to
package.json or a lockfile need a sit-down before a PR: they may change dependencies.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import VettingStepSpec

SCRIPTS = ("lint", "typecheck", "test", "build")
LOCKFILES = {
    "pnpm-lock.yaml": ("pnpm", "pnpm install --frozen-lockfile"),
    "yarn.lock": ("yarn", "yarn install --frozen-lockfile"),
    "package-lock.json": ("npm", "npm ci"),
}
DEPENDENCY_FILES = ("package.json", *LOCKFILES, "npm-shrinkwrap.json")
SOURCES = ("src/", "app/", "pages/", "components/", "lib/", "tests/")

HINTS = """\
Web racket. Match the existing components, naming and styling conventions. Before
committing, run the repo's own package.json scripts (lint, typecheck, test, build, whichever
exist) and add or update tests for the change. Don't add or change dependencies
(package.json dependencies, lockfiles) unless the job asks for it: that needs Don's
sit-down before a PR."""


class WebTrade:
    name = "web"

    def vetting(self, racket: Racket) -> list[VettingStepSpec]:
        root = racket.racket_path
        scripts = _scripts(root / "package.json")
        if scripts is None:
            return []
        runner, install = _tooling(root)
        specs: list[VettingStepSpec] = []
        if install is not None:
            specs.append(VettingStepSpec("install", "cmd", install))
        specs += [
            VettingStepSpec(script, "cmd", f"CI=true {runner} run {script}")
            for script in SCRIPTS
            if script in scripts
        ]
        return specs

    def old_job_sources(self, racket: Racket) -> list[str]:
        return [d for d in SOURCES if (racket.racket_path / d).is_dir()]

    def crew_floor(self, job: Job, diff_paths: list[str]) -> CrewName | None:
        return None

    def sitdown_triggers(self, job: Job, diff_paths: list[str]) -> list[str]:
        deps = [p for p in diff_paths if PurePosixPath(p).name in DEPENDENCY_FILES]
        return ["dependency declarations changed: " + ", ".join(deps)] if deps else []

    def contract_hints(self) -> str:
        return HINTS


def _tooling(root: Path) -> tuple[str, str | None]:
    for lockfile, (runner, install) in LOCKFILES.items():
        if (root / lockfile).is_file():
            return runner, install
    return "npm", None


def _scripts(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return scripts if isinstance(scripts, dict) else {}
