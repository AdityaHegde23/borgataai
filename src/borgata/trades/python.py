"""The `python` trade: ruff, pyright and pytest where the repo uses them (§5, §11).

Tools are detected from the repo, never assumed: a `[tool.<name>]` table or config file, or
the tool among the declared dependencies; pytest also whenever a `tests/` folder exists.
Commands go through `uv run` when the repo has a `uv.lock`. Changes to dependency
declarations or migrations need a sit-down before a PR. Since only paths are known here,
any change to `pyproject.toml` counts: it may carry the dependencies.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

from borgata.models import CrewName, Job, Racket
from borgata.plugins.protocols import VettingStepSpec

DEPENDENCY_FILES = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "Pipfile.lock",
    "poetry.lock",
    "uv.lock",
)
_REQUIREMENTS = re.compile(r"^requirements.*\.(txt|in)$")
_MIGRATION_DIRS = ("migrations", "alembic")
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

HINTS = """\
Python racket. Match the existing layout, naming and type hints. Before committing, run the
repo's own checks (ruff, pyright, pytest, whichever it uses) and add or update tests for
the change. Don't add or change dependencies (pyproject.toml, requirements*.txt, lock
files) or migrations unless the job asks for it: those need Don's sit-down before a PR."""


class PythonTrade:
    name = "python"

    def vetting(self, racket: Racket) -> list[VettingStepSpec]:
        root = racket.racket_path
        pyproject = _load_toml(root / "pyproject.toml")
        tools = pyproject.get("tool", {}) if isinstance(pyproject.get("tool"), dict) else {}
        deps = declared_packages(root, pyproject)
        run = "uv run " if (root / "uv.lock").is_file() else ""
        specs: list[VettingStepSpec] = []
        if "ruff" in tools or _any_file(root, "ruff.toml", ".ruff.toml") or "ruff" in deps:
            specs.append(VettingStepSpec("ruff_check", "cmd", f"{run}ruff check ."))
            specs.append(VettingStepSpec("ruff_format", "cmd", f"{run}ruff format --check ."))
        if "pyright" in tools or _any_file(root, "pyrightconfig.json") or "pyright" in deps:
            specs.append(VettingStepSpec("pyright", "cmd", f"{run}pyright"))
        if (
            (root / "tests").is_dir()
            or "pytest" in tools
            or _any_file(root, "pytest.ini")
            or "pytest" in deps
        ):
            specs.append(VettingStepSpec("pytest", "cmd", f"{run}pytest -q"))
        return specs

    def old_job_sources(self, racket: Racket) -> list[str]:
        return [d for d in ("src/", "tests/") if (racket.racket_path / d).is_dir()]

    def crew_floor(self, job: Job, diff_paths: list[str]) -> CrewName | None:
        return None

    def sitdown_triggers(self, job: Job, diff_paths: list[str]) -> list[str]:
        deps = [p for p in diff_paths if _is_dependency_file(p)]
        migrations = [p for p in diff_paths if _is_migration(p)]
        reasons: list[str] = []
        if deps:
            reasons.append("dependency declarations changed: " + ", ".join(deps))
        if migrations:
            reasons.append("migrations changed: " + ", ".join(migrations))
        return reasons

    def contract_hints(self) -> str:
        return HINTS


def declared_packages(root: Path, pyproject: dict[str, Any]) -> set[str]:
    """Normalised names of every package the repo declares, in any common place."""
    names: set[str] = set()
    project = pyproject.get("project", {})
    if isinstance(project, dict):
        names |= _names(project.get("dependencies", []))
        for group in (project.get("optional-dependencies") or {}).values():
            names |= _names(group)
    for group in (pyproject.get("dependency-groups") or {}).values():
        names |= _names(group)
    tool = pyproject.get("tool", {})
    if isinstance(tool, dict):
        names |= _names((tool.get("uv") or {}).get("dev-dependencies", []))
        poetry = tool.get("poetry") or {}
        names |= _keys(poetry.get("dependencies")) | _keys(poetry.get("dev-dependencies"))
        for group in (poetry.get("group") or {}).values():
            names |= _keys((group or {}).get("dependencies"))
    for req in root.glob("requirements*.txt"):
        names |= _names(req.read_text(errors="replace").splitlines())
    return names


def _names(items: object) -> set[str]:
    out: set[str] = set()
    if not isinstance(items, list):
        return out
    for item in items:
        if isinstance(item, str) and not item.lstrip().startswith(("#", "-")):
            match = _NAME.match(item)
            if match:
                out.add(_normalise(match.group(1)))
    return out


def _keys(table: object) -> set[str]:
    return {_normalise(k) for k in table} if isinstance(table, dict) else set()


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _is_dependency_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return name in DEPENDENCY_FILES or bool(_REQUIREMENTS.match(name))


def _is_migration(path: str) -> bool:
    return any(part in _MIGRATION_DIRS for part in PurePosixPath(path).parts[:-1])


def _any_file(root: Path, *names: str) -> bool:
    return any((root / n).is_file() for n in names)


def _load_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
