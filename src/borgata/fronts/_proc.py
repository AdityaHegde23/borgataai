"""Subprocess helpers shared by front plugins: explicit env, optional token from Keychain."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

_ALLOW = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "TERM", "LANG", "LC_ALL", "TMPDIR")


class FrontError(Exception):
    pass


def env(token_var: str | None = None, token_account: str | None = None) -> dict[str, str]:
    """Allowlisted env; the host token comes from Keychain (service `borgata`) if present,
    otherwise the CLI's own login is used."""
    out = {k: os.environ[k] for k in _ALLOW if k in os.environ}
    if token_var and token_account:
        try:
            import keyring

            token = keyring.get_password("borgata", token_account)
        except Exception:  # keyring backend missing or locked: fall back to the CLI login
            token = None
        if token:
            out[token_var] = token
    return out


def run(args: list[str], cwd: Path, env_: dict[str, str], timeout: int = 120) -> str:
    try:
        out = subprocess.run(
            args, cwd=cwd, env=env_, capture_output=True, text=True, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FrontError(f"{args[0]} failed: {exc}") from exc
    if out.returncode != 0:
        raise FrontError(f"{' '.join(args[:3])} failed: {out.stderr.strip()[-500:]}")
    return out.stdout.strip()


def push_branch(repo: Path, branch: str, base: str, env_: dict[str, str]) -> None:
    """Push the job branch to origin by explicit refspec. Never the base branch.

    `--force-with-lease`: a job branch rebased onto a fresh base (D-026) replaces what the
    PR had, but never commits someone else pushed to it since we last saw it."""
    if branch == base or branch in ("main", "master", "develop"):
        raise FrontError(f"refusing to push protected branch {branch!r}")
    run(
        [
            "git",
            "-C",
            str(repo),
            "push",
            f"--force-with-lease=refs/heads/{branch}",
            "origin",
            f"refs/heads/{branch}:refs/heads/{branch}",
        ],
        repo,
        env_,
    )
