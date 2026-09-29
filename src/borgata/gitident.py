"""Per-racket git identity (D-025): who Borgata's commits are authored and committed as.

A racket may set `git.author_name` and `git.author_email` (manifest, then the
`rackets.settings` JSON). When set, Capo hits, vetting commands and Borgata's own rebases get
explicit `GIT_AUTHOR_*` / `GIT_COMMITTER_*` variables, added on top of their allowlisted
environment, never inherited. Without it, git uses the machine's own config as before.
The settings column can be edited after enlisting, so the values are validated again here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from borgata.models import Racket

EMAIL_PATTERN = r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"
NAME_PATTERN = r"^[^\x00-\x1f<>]+$"  # no control characters (newlines) and no angle brackets
_EMAIL = re.compile(EMAIL_PATTERN)
_NAME = re.compile(NAME_PATTERN)
NAME_MAX = 100
EMAIL_MAX = 254


class IdentityError(ValueError):
    pass


@dataclass(frozen=True)
class GitIdentity:
    name: str
    email: str

    def env(self) -> dict[str, str]:
        return {
            "GIT_AUTHOR_NAME": self.name,
            "GIT_AUTHOR_EMAIL": self.email,
            "GIT_COMMITTER_NAME": self.name,
            "GIT_COMMITTER_EMAIL": self.email,
        }


def valid_email(value: str) -> bool:
    return len(value) <= EMAIL_MAX and bool(_EMAIL.match(value))


def valid_name(value: str) -> bool:
    return 0 < len(value) <= NAME_MAX and value.strip() == value and bool(_NAME.match(value))


def identity_for(racket: Racket) -> GitIdentity | None:
    """The racket's commit identity, or None to use git's own config.

    Raises IdentityError for a half-set or malformed identity: committing to a client repo
    under the wrong name is worse than not committing.
    """
    git: Any = racket.settings.get("git") or {}
    if not isinstance(git, dict):
        return None
    name, email = git.get("author_name"), git.get("author_email")
    if name is None and email is None:
        return None
    if not isinstance(name, str) or not isinstance(email, str):
        raise IdentityError("git.author_name and git.author_email must be set together")
    if not valid_name(name):
        raise IdentityError("git.author_name must be one line without < or >")
    if not valid_email(email):
        raise IdentityError("git.author_email is not an email address")
    return GitIdentity(name, email)


def identity_env(racket: Racket) -> dict[str, str]:
    """The four GIT_* variables for the racket, or {} when it has no identity."""
    ident = identity_for(racket)
    return ident.env() if ident else {}
