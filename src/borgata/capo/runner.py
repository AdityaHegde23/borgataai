"""Runner process for one hit: `python -m borgata.capo.runner <hit-id> [--settings-json J]`.

Spawned by the Underboss engine in its own session, so the engine can restart without
killing the hit (DECISIONS D-006). Writes its pid to the hit folder so the engine can tell
a live hit from one lost to a crash or reboot.
"""

from __future__ import annotations

import argparse
import os
import sys

from borgata import log
from borgata.capo.dispatcher import DispatchError, hit_dir_for, run_hit
from borgata.config import Settings, load_settings
from borgata.db.connection import connect
from borgata.plugins.registry import get_registry

RUNNER_PID = "runner.pid"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="borgata-capo-runner")
    parser.add_argument("hit_id")
    parser.add_argument("--settings-json", default=None)
    args = parser.parse_args(argv)
    log.configure()
    settings = (
        Settings.model_validate_json(args.settings_json) if args.settings_json else load_settings()
    )
    hit_dir = hit_dir_for(settings, args.hit_id)
    hit_dir.mkdir(parents=True, exist_ok=True)
    (hit_dir / RUNNER_PID).write_text(str(os.getpid()))
    conn = connect(settings.db_path)
    try:
        run_hit(conn, settings, get_registry(), args.hit_id)
    except DispatchError as exc:
        print(f"runner: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
