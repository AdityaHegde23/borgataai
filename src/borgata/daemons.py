"""Start and stop Borgata's long-running processes: the Underboss engine, the Lookout and
the Books (and, under launchd, the daily Recruiter check). Ollama is never touched.

Two modes, picked automatically:
- launchd: the agents from `borgata launchd install` are in ~/Library/LaunchAgents; they are
  booted out / bootstrapped (KeepAlive would restart a plain kill).
- pid files: otherwise each daemon runs as `python -m borgata …` in its own session, with
  its pid in <data>/run/<name>.pid and its log in <data>/logs/<name>.log.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from borgata.config import Settings
from borgata.launchd import AGENTS, LABEL_PREFIX

DAEMONS: dict[str, list[str]] = {
    "underboss": ["underboss", "run"],
    "lookout": ["lookout", "run"],
    "books": ["books", "serve"],
    "audience": ["audience", "run"],
}


def mode() -> str:
    return "launchd" if any(AGENTS.glob(f"{LABEL_PREFIX}*.plist")) else "pidfile"


def status(settings: Settings) -> dict[str, bool]:
    if mode() == "launchd":
        return {name: _launchd_running(name) for name in DAEMONS}
    return {name: _pid_alive(_pid(settings, name)) for name in DAEMONS}


def start(settings: Settings, names: list[str] | None = None) -> list[str]:
    names = names or list(DAEMONS)
    if mode() == "launchd":
        return [n for n in _launchd_names(names) if _launchctl("bootstrap", n)]
    started = []
    for name in names:
        if _pid_alive(_pid(settings, name)):
            continue
        logs = settings.data_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / f"{name}.log").open("a") as out:
            proc = subprocess.Popen(
                command(name),
                cwd=settings.home,
                env={**os.environ, "BORGATA_HOME": str(settings.home)},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        _pid_file(settings, name).write_text(str(proc.pid))
        started.append(name)
    return started


def stop(settings: Settings, names: list[str] | None = None, grace_s: float = 8.0) -> list[str]:
    names = names or list(DAEMONS)
    if mode() == "launchd":
        return [n for n in _launchd_names(names) if _launchctl("bootout", n)]
    stopped = []
    for name in names:
        pid = _pid(settings, name)
        if _pid_alive(pid):
            assert pid is not None
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGTERM)
            deadline = time.monotonic() + grace_s
            while _pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.2)
            if _pid_alive(pid):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(pid, signal.SIGKILL)
            stopped.append(name)
        _pid_file(settings, name).unlink(missing_ok=True)
    return stopped


# --------------------------------------------------------------------- helpers


def command(name: str) -> list[str]:
    return [sys.executable, "-m", "borgata", *DAEMONS[name]]


def _pid_file(settings: Settings, name: str) -> Path:
    run = settings.data_dir / "run"
    run.mkdir(parents=True, exist_ok=True)
    return run / f"{name}.pid"


def _pid(settings: Settings, name: str) -> int | None:
    path = _pid_file(settings, name)
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # a root pid we cannot signal; the command line decides if it is ours
    out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    return "borgata" in out.stdout  # a reused pid after a reboot isn't ours


def _launchd_names(names: list[str]) -> list[str]:
    # The daily Recruiter check and Jimmy's nightly digest pause and resume with everything else.
    return [*names, "recruiter", "jimmy-digest"] if set(names) == set(DAEMONS) else names


def _launchctl(verb: str, name: str) -> bool:
    plist = AGENTS / f"{LABEL_PREFIX}{name}.plist"
    if not plist.is_file():
        return False
    target = f"gui/{os.getuid()}"
    args = [target, str(plist)] if verb == "bootstrap" else [f"{target}/{LABEL_PREFIX}{name}"]
    return subprocess.run(["launchctl", verb, *args], capture_output=True).returncode == 0


def _launchd_running(name: str) -> bool:
    out = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LABEL_PREFIX}{name}"],
        capture_output=True,
        text=True,
    )
    return out.returncode == 0 and "state = running" in out.stdout
