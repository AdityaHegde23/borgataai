"""Timestamps. Everything Borgata stores is ISO-8601 UTC."""

from __future__ import annotations

from datetime import UTC, datetime


def now_iso() -> str:
    """Current time as ISO-8601 UTC with millisecond precision, e.g. 2026-09-24T07:00:00.000Z."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
