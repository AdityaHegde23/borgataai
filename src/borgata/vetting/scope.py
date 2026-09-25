"""Scope: the branch only touches paths the contract allowed (§11).

Every path touched by any commit in base..HEAD is checked, not only the net diff. With no
allowed globs any path in the repo is fine; with globs, each path must match one. Either
way, some paths are always out of scope: `.git/`, `.borgata/` (the racket's manifest and
rules), anything that resolves outside the repo, and symlinks pointing outside it.

Globs are relative to the repo root: `*` and `?` stay within one path segment, `**` spans
segments, and a pattern also covers everything under it (`src` and `src/` mean `src/**`).
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path, PurePosixPath

from borgata.config import VettingSettings
from borgata.plugins.protocols import VettingResult, VettingStepSpec
from borgata.vetting import git

ALWAYS_FORBIDDEN = (".git", ".borgata")
_SYMLINK_MODE = "120000"


class ScopeStep:
    """Vetting step `scope`."""

    name = "scope"

    def __init__(self, settings: VettingSettings | None = None) -> None:
        self.settings = settings or VettingSettings()

    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult:
        if not spec.base or not spec.head:
            return VettingResult(False, "Scope needs the base and HEAD commits; failing closed.")
        try:
            patterns = [compile_glob(g) for g in spec.allowed_paths]
        except ValueError as exc:
            return VettingResult(False, f"Invalid allowed path in the contract: {exc}")
        try:
            paths = git.touched_paths(turf, spec.base, spec.head)
            links = symlink_targets(turf, spec.head, set(paths))
        except git.GitError as exc:
            return VettingResult(False, f"Scope could not list the branch's changes: {exc}")
        problems = [p for path in paths if (p := check_path(turf, path, patterns, links))]
        if problems:
            allowed = ", ".join(spec.allowed_paths) or "any path in the repo"
            return VettingResult(
                False,
                f"{len(problems)} path(s) out of scope (allowed: {allowed}):\n"
                + "\n".join(f"- {p}" for p in problems),
            )
        return VettingResult(True, f"All {len(paths)} touched path(s) are in scope.")


def check_path(
    turf: Path, path: str, patterns: list[re.Pattern[str]], links: dict[str, str]
) -> str | None:
    """Why `path` is out of scope, or None if it's fine."""
    parts = PurePosixPath(path).parts
    if PurePosixPath(path).is_absolute() or ".." in parts:
        return f"{path}: outside the repo"
    if parts and parts[0] in ALWAYS_FORBIDDEN:
        return f"{path}: {parts[0]}/ is never in scope"
    if not _inside(turf, turf / path):
        return f"{path}: resolves outside the repo"
    if path in links and (why := _bad_link(turf, path, links[path])):
        return f"{path}: {why}"
    if patterns and not any(p.fullmatch(path) for p in patterns):
        return f"{path}: not in the contract's allowed paths"
    return None


def compile_glob(glob: str) -> re.Pattern[str]:
    raw = glob.strip()
    pure = PurePosixPath(raw)
    if not raw or pure.is_absolute() or raw.startswith("~") or ".." in pure.parts:
        raise ValueError(f"{glob!r} (globs are relative to the repo root)")
    raw = raw.removeprefix("./").rstrip("/")
    out: list[str] = []
    i = 0
    while i < len(raw):
        if raw.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif raw.startswith("**", i):
            out.append(".*")
            i += 2
        elif raw[i] == "*":
            out.append("[^/]*")
            i += 1
        elif raw[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(raw[i]))
            i += 1
    return re.compile("".join(out) + "(?:/.*)?")


def symlink_targets(turf: Path, head: str, paths: set[str]) -> dict[str, str]:
    """Targets of the symlinks among `paths` as committed at `head`."""
    out = git.run(turf, "ls-tree", "-r", "-z", head)
    targets: dict[str, str] = {}
    for entry in out.stdout.split("\0"):
        meta, _, path = entry.partition("\t")
        fields = meta.split()
        if len(fields) == 3 and fields[0] == _SYMLINK_MODE and path in paths:
            targets[path] = git.run(turf, "cat-file", "blob", fields[2]).stdout
    return targets


def _bad_link(turf: Path, path: str, target: str) -> str | None:
    if target.startswith("/") or target.startswith("~"):
        return f"symlink to an absolute path ({target})"
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    first = PurePosixPath(joined).parts[0] if joined not in ("", ".") else ""
    if joined == ".." or joined.startswith("../"):
        return f"symlink points outside the repo ({target})"
    if first in ALWAYS_FORBIDDEN:
        return f"symlink points into {first}/ ({target})"
    if not _inside(turf, turf / joined):
        return f"symlink resolves outside the repo ({target})"
    return None


def _inside(turf: Path, candidate: Path) -> bool:
    return candidate.resolve().is_relative_to(turf.resolve())
