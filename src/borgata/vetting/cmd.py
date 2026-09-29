"""The `cmd` vetting step: one shell command from a trade or a manifest, run in the turf.

`/bin/sh -c <cmd>` with the turf as working directory, no stdin, and an environment built
from the vetting allowlist only, plus the racket's git identity if it has one (D-025).
It runs in its own process group so a timeout kills the whole tree (test runners, build
daemons), not just the shell. Passes on exit code 0.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from pathlib import Path

from borgata.config import VettingSettings
from borgata.plugins.protocols import VettingResult, VettingStepSpec
from borgata.vetting.env import build_env

_DRAIN_S = 10


class CmdStep:
    """Vetting step `cmd`."""

    name = "cmd"

    def __init__(self, settings: VettingSettings | None = None) -> None:
        self.settings = settings or VettingSettings()

    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult:
        if not spec.cmd or not spec.cmd.strip():
            return VettingResult(False, f"Step {spec.name!r} has no command.")
        timeout = spec.timeout_s or self.settings.cmd_timeout_min * 60
        proc = subprocess.Popen(
            ["/bin/sh", "-c", spec.cmd],
            cwd=turf,
            env={**build_env(), **dict(spec.env)},  # identity added explicitly (D-025)
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        try:
            output, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            try:
                output, _ = proc.communicate(timeout=_DRAIN_S)
            except subprocess.TimeoutExpired:  # something escaped the group and holds the pipe
                output = ""
            return VettingResult(False, f"$ {spec.cmd}\n{output}\n[timed out after {timeout:g}s]")
        passed = proc.returncode == 0
        return VettingResult(passed, f"$ {spec.cmd}\n{output}\n[exit {proc.returncode}]")


def _kill_group(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
