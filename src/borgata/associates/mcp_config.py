"""Generate a hit's Claude Code MCP config from the racket's enabled associates (§3.6, §8.3).

The config lists exactly the associates the racket enabled, nothing else, and the Capo runs
with `--mcp-config <file> --strict-mcp-config`, so a racket without an associate physically
can't reach it.

Egress policy (§14): an associate with `egress = true` is only ever included because the
racket listed it (enabling is always explicit and per racket), *and* only while the family
allows egress at all (`allow_egress`, from `[associates] allow_egress` in borgata.toml). If
the family forbids egress and the racket lists an egress associate, generation fails rather
than silently dropping it, so the hit is refused instead of running with missing tools.

Secret env values are read from the Keychain here, at generation time, and only ever written
into the per-hit file (0600, outside the turf, deleted after the hit), never logged.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import keyring
import keyring.errors

from borgata.associates.registry import Associate, AssociateError

KEYRING_SERVICE = "borgata"

SecretLookup = Callable[[str, str], str | None]


def keyring_user(associate_id: str, var: str) -> str:
    """The Keychain account name holding one associate's secret, e.g. `web_search:API_KEY`."""
    return f"{associate_id}:{var}"


def generate(
    associates_enabled: Sequence[str],
    registry: dict[str, Associate],
    *,
    allow_egress: bool,
    get_secret: SecretLookup | None = None,
) -> dict[str, Any]:
    """`{"mcpServers": {...}}` for exactly the enabled associates.

    Raises AssociateError for an unknown id, an egress associate the family doesn't allow,
    or a secret missing from the Keychain. `get_secret(service, user)` defaults to keyring.
    """
    lookup = get_secret or keyring.get_password
    servers: dict[str, Any] = {}
    for associate_id in dict.fromkeys(associates_enabled):  # dedupe, keep order
        associate = registry.get(associate_id)
        if associate is None:
            raise AssociateError(f"unknown associate {associate_id!r} (not in associates.toml)")
        if associate.egress and not allow_egress:
            raise AssociateError(
                f"associate {associate_id!r} sends data off the machine (egress) and the "
                "family does not allow egress"
            )
        servers[associate_id] = _server(associate_id, associate, lookup)
    return {"mcpServers": servers}


def _server(associate_id: str, associate: Associate, lookup: SecretLookup) -> dict[str, Any]:
    server: dict[str, Any] = {
        "type": "stdio",
        "command": associate.command,
        "args": list(associate.args),
    }
    if associate.env:
        server["env"] = {var: _secret(associate_id, var, lookup) for var in associate.env}
    return server


def _secret(associate_id: str, var: str, lookup: SecretLookup) -> str:
    user = keyring_user(associate_id, var)
    try:
        value = lookup(KEYRING_SERVICE, user)
    except keyring.errors.KeyringError as exc:
        raise AssociateError(f"keychain lookup failed for {KEYRING_SERVICE}/{user}") from exc
    if not value:
        raise AssociateError(
            f"associate {associate_id!r} needs {var}: add it to the Keychain as service "
            f"{KEYRING_SERVICE!r}, account {user!r}"
        )
    return value


def write_mcp_config(path: Path, config: dict[str, Any]) -> None:
    """Write the config readable by Don's user only (0600): it may hold resolved secrets."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)  # also tighten a file that already existed
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(config, f, indent=2, sort_keys=True)
            f.write("\n")
    finally:
        if fd != -1:
            os.close(fd)
