"""Which brain an agent tick uses (D-049): the local model, Claude through Claude Code (Don's
plan, the default), or Claude through the Anthropic API with a key from the Keychain.

Family settings (Books → Settings) give the defaults; a racket may override how its
Consigliere reaches Claude. A closed Bank sends every agent back to the local crew.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Literal

from borgata import agentcode, keys
from borgata.config import Settings
from borgata.db import family
from borgata.models import Racket

Kind = Literal["local", "claude_code", "api"]
ACCESS_KEY = "claude_access"  # family: "code" (default) | "api"
UNDERBOSS_CREW = "underboss_crew"  # family: "local" (default) | "claude"
DEFAULT_CONSIGLIERE_CREW = "default_consigliere_crew"  # family: for new rackets


@dataclass(frozen=True)
class Route:
    kind: Kind
    reason: str
    key_account: str | None = None


def family_access(conn: sqlite3.Connection) -> str:
    return "api" if family.get(conn, ACCESS_KEY) == "api" else "code"


def racket_access(conn: sqlite3.Connection, racket: Racket) -> str:
    own = str((racket.settings.get("claude") or {}).get("access") or "")
    return own if own in ("code", "api") else family_access(conn)


def for_consigliere(conn: sqlite3.Connection, settings: Settings, racket: Racket) -> Route:
    if racket.consigliere_crew != "claude":
        return Route("local", "the racket's Consigliere crew is local")
    return _claude(conn, settings, racket_access(conn, racket), keys.racket_account(racket.id))


def underboss_crew(conn: sqlite3.Connection, settings: Settings) -> str:
    """The Family setting if Don chose one, else `engine.underboss_crew` from the config."""
    return family.get(conn, UNDERBOSS_CREW) or settings.engine.underboss_crew


def for_underboss(conn: sqlite3.Connection, settings: Settings) -> Route:
    if underboss_crew(conn, settings) != "claude":
        return Route("local", "the Underboss crew is local")
    return _claude(conn, settings, family_access(conn), None)


def _claude(
    conn: sqlite3.Connection, settings: Settings, access: str, racket_account: str | None
) -> Route:
    if family.get(conn, "bank", "open") == "closed":
        return Route("local", "the Bank is closed")
    if access == "api":
        for account in (racket_account, keys.ANTHROPIC):
            if account and keys.get(account):
                return Route("api", "API key", account)
        reason = "no API key saved; using Claude Code instead"
    else:
        reason = "Claude Code"
    if agentcode.available(settings):
        return Route("claude_code", reason)
    return Route("local", "the claude command isn't installed")
