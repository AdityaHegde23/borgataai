"""The `imessage` Wire channel: Messages.app via osascript (docs/PROJECT.md §8.6).

The handle and the message are passed as argv items to an `on run argv` script, never
spliced into AppleScript source, so no text can inject script. The handle comes from
[wire] imessage_to (a phone number or Apple ID email; not a secret).
"""

from __future__ import annotations

import re
import subprocess

import structlog

from borgata.config import WireConfig

log = structlog.get_logger(__name__)

SCRIPT = """on run argv
  set theHandle to item 1 of argv
  set theMessage to item 2 of argv
  tell application "Messages"
    set theService to 1st account whose service type = iMessage
    send theMessage to participant theHandle of theService
  end tell
end run"""

# Phone number or email. Never starts with '-', so osascript can't read it as an option.
HANDLE = re.compile(r"(\+?[0-9][0-9 ()-]{3,}|[^\s@-][^\s@]*@[^\s@]+\.[^\s@]+)")


def valid_handle(handle: str) -> bool:
    return bool(HANDLE.fullmatch(handle.strip()))


def osascript_argv(handle: str, message: str) -> list[str]:
    """The exact osascript command: script first, then the handle and message as argv."""
    return ["osascript", "-e", SCRIPT, handle.strip(), message]


class IMessageChannel:
    name = "imessage"

    def __init__(self, config: WireConfig | None = None) -> None:
        self.config = config or WireConfig()

    def send(self, message: str, *, urgent: bool) -> bool:
        handle = self.config.imessage_to
        if not valid_handle(handle):
            log.warning("imessage_not_configured", hint="set [wire] imessage_to")
            return False
        try:
            proc = subprocess.run(
                osascript_argv(handle, message),
                capture_output=True,
                text=True,
                timeout=self.config.send_timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.error("imessage_failed", error=type(exc).__name__)
            return False
        if proc.returncode != 0:
            log.error("imessage_failed", returncode=proc.returncode, stderr=proc.stderr[-300:])
            return False
        return True
