"""The `facetime` Wire channel: a best-effort FaceTime Audio ring (docs/PROJECT.md §8.6).

Only for the "wake me" subset (DB, Omertà, Lookout), configured in [wire] wake_channels.
It opens a `facetime-audio://` URL for the [wire] imessage_to handle; macOS may ask to
confirm the call, so a successful launch is all it can report.
"""

from __future__ import annotations

import subprocess
from urllib.parse import quote

import structlog

from borgata.config import WireConfig
from borgata.wire.imessage import valid_handle

log = structlog.get_logger(__name__)


def facetime_argv(handle: str) -> list[str]:
    compact = "".join(ch for ch in handle.strip() if ch not in " ()-")
    return ["open", "facetime-audio://" + quote(compact, safe="+@.")]


class FaceTimeChannel:
    name = "facetime"

    def __init__(self, config: WireConfig | None = None) -> None:
        self.config = config or WireConfig()

    def send(self, message: str, *, urgent: bool) -> bool:
        handle = self.config.imessage_to
        if not valid_handle(handle):
            log.warning("facetime_not_configured", hint="set [wire] imessage_to")
            return False
        try:
            proc = subprocess.run(
                facetime_argv(handle),
                capture_output=True,
                timeout=self.config.send_timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.error("facetime_failed", error=type(exc).__name__)
            return False
        return proc.returncode == 0
