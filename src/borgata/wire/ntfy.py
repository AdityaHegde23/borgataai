"""The `ntfy` Wire channel: HTTP POST to <server>/<topic> (docs/PROJECT.md §8.6).

The topic is effectively a password, so it lives in the Keychain ('borgata' /
'ntfy_topic'), never in config or logs. The server comes from [wire] ntfy_server.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from urllib.parse import quote

import keyring
import keyring.errors
import structlog

from borgata.config import WireConfig

log = structlog.get_logger(__name__)

KEYRING_SERVICE = "borgata"
KEYRING_TOPIC = "ntfy_topic"


def topic() -> str | None:
    """The ntfy topic from the Keychain, or None if unset or unreadable."""
    try:
        return keyring.get_password(KEYRING_SERVICE, KEYRING_TOPIC) or None
    except keyring.errors.KeyringError as exc:
        log.error("ntfy_keyring_failed", error=type(exc).__name__)
        return None


def build_request(
    server: str, topic_: str, message: str, *, urgent: bool
) -> urllib.request.Request:
    url = server.rstrip("/") + "/" + quote(topic_, safe="")
    return urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        method="POST",
        headers={
            "Title": "Borgata P1",
            "Priority": "urgent" if urgent else "high",
            "Tags": "rotating_light",
        },
    )


class NtfyChannel:
    name = "ntfy"

    def __init__(self, config: WireConfig | None = None) -> None:
        self.config = config or WireConfig()

    def send(self, message: str, *, urgent: bool) -> bool:
        topic_ = topic()
        if topic_ is None:
            log.warning("ntfy_not_configured", hint="keyring set borgata ntfy_topic")
            return False
        request = build_request(self.config.ntfy_server, topic_, message, urgent=urgent)
        try:
            with urllib.request.urlopen(request, timeout=self.config.send_timeout_s) as resp:
                status = int(resp.status)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # Never log the URL: it carries the topic.
            log.error("ntfy_failed", error=type(exc).__name__)
            return False
        if not 200 <= status < 300:
            log.error("ntfy_failed", status=status)
            return False
        return True
