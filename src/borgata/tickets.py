"""Tickets on jobs (D-028): an outside reference such as `PROJ-123` or `#45`.

A job with a ticket gets the branch `<prefix><ticket-slug>-<job-id>` and PR titles
prefixed `[<ticket>] `, so a client's tracker links the work.
"""

from __future__ import annotations

import re

TICKET_PATTERN = r"^[A-Za-z0-9#][A-Za-z0-9#._/-]{0,39}$"
_TICKET = re.compile(TICKET_PATTERN)
_SLUG_CHARS = re.compile(r"[^a-z0-9]+")
SLUG_MAX = 40


class TicketError(ValueError):
    pass


def clean(ticket: str | None) -> str | None:
    """The ticket stripped, None if empty; TicketError if it isn't a plain reference."""
    if ticket is None or not ticket.strip():
        return None
    value = ticket.strip()
    if not _TICKET.match(value) or ".." in value:
        raise TicketError(f"ticket {ticket!r} must look like PROJ-123 or #45")
    return value


def slug(ticket: str) -> str:
    """`PROJ-123` -> `proj-123`, `#45` -> `45`: safe inside a branch name."""
    return _SLUG_CHARS.sub("-", ticket.lower()).strip("-")[:SLUG_MAX].strip("-")


def pr_title(ticket: str | None, title: str) -> str:
    if not ticket or f"[{ticket}]" in title:
        return title
    return f"[{ticket}] {title}"
