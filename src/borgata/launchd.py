"""launchd plists for the always-on pieces (§4 components; DECISIONS D-008).

`render` writes them to <home>/launchd/; `install` copies them to ~/Library/LaunchAgents and
loads them; `uninstall` unloads and removes them. Nothing is installed automatically.
"""

from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from borgata.config import Settings

LABEL_PREFIX = "com.borgata."
AGENTS = Path.home() / "Library" / "LaunchAgents"


def plists(settings: Settings) -> dict[str, dict[str, Any]]:
    python = sys.executable
    logs = settings.data_dir / "logs"
    env = {"BORGATA_HOME": str(settings.home), "PATH": "/opt/homebrew/bin:/usr/bin:/bin"}

    def daemon(name: str, args: list[str], **extra: Any) -> dict[str, Any]:
        return {
            "Label": LABEL_PREFIX + name,
            "ProgramArguments": [python, "-m", "borgata", *args],
            "WorkingDirectory": str(settings.home),
            "EnvironmentVariables": env,
            "StandardOutPath": str(logs / f"{name}.log"),
            "StandardErrorPath": str(logs / f"{name}.log"),
            **extra,
        }

    return {
        "underboss": daemon("underboss", ["underboss", "run"], KeepAlive=True, RunAtLoad=True),
        "lookout": daemon("lookout", ["lookout", "run"], KeepAlive=True, RunAtLoad=True),
        "books": daemon("books", ["books", "serve"], KeepAlive=True, RunAtLoad=True),
        "audience": daemon("audience", ["audience", "run"], KeepAlive=True, RunAtLoad=True),
        "recruiter": daemon(
            "recruiter", ["recruit"], StartCalendarInterval={"Hour": 7, "Minute": 0}
        ),
        # A Mac asleep at that hour runs it on wake (launchd coalesces missed calendar jobs).
        "jimmy-digest": daemon(
            "jimmy-digest",
            ["jimmy", "digest"],
            StartCalendarInterval={"Hour": settings.audience.digest_hour, "Minute": 30},
        ),
    }


def render(settings: Settings, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    written = []
    for name, body in plists(settings).items():
        path = out_dir / f"{LABEL_PREFIX}{name}.plist"
        path.write_bytes(plistlib.dumps(body))
        written.append(path)
    return written


def install(settings: Settings) -> list[Path]:
    paths = render(settings, settings.home / "launchd")
    AGENTS.mkdir(parents=True, exist_ok=True)
    for path in paths:
        target = AGENTS / path.name
        shutil.copy(path, target)
        subprocess.run(["launchctl", "unload", str(target)], capture_output=True)
        subprocess.run(["launchctl", "load", str(target)], check=True)
    return paths


def uninstall() -> list[Path]:
    removed = []
    for target in AGENTS.glob(f"{LABEL_PREFIX}*.plist"):
        subprocess.run(["launchctl", "unload", str(target)], capture_output=True)
        target.unlink()
        removed.append(target)
    return removed
