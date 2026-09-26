"""Small git helpers for vetting steps. Every call runs with the allowlisted environment.

Hooks and fsmonitor are switched off, so repo config written on the turf can't run code
when vetting inspects it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from borgata.vetting.env import build_env

_HARDENING = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
_TIMEOUT_S = 120


class GitError(Exception):
    pass


def run(turf: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    out = subprocess.run(
        ["git", *_HARDENING, "-C", str(turf), *args],
        capture_output=True,
        text=True,
        errors="replace",
        env=build_env(),
        stdin=subprocess.DEVNULL,
        timeout=_TIMEOUT_S,
    )
    if check and out.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out


def resolve(turf: Path, ref: str) -> str | None:
    """The commit `ref` names in the turf, or None. Refs that look like options are refused."""
    if not ref or ref.startswith("-"):
        return None
    out = run(turf, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    return (out.stdout.strip() or None) if out.returncode == 0 else None


def current_branch(turf: Path) -> str | None:
    out = run(turf, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    return (out.stdout.strip() or None) if out.returncode == 0 else None


def touched_paths(turf: Path, base: str, head: str) -> list[str]:
    """Every path any commit in base..head touched (not just the net diff), first-seen order."""
    out = run(
        turf, "log", "-m", "--no-renames", "--name-only", "--format=", "-z", f"{base}..{head}"
    )
    seen: dict[str, None] = {}
    for entry in out.stdout.split("\0"):
        entry = entry.strip("\n")
        if entry:
            seen.setdefault(entry, None)
    return list(seen)
