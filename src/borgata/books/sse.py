"""Live updates: a Server-Sent Events stream that fires whenever the ledger grows (§13).

Every state change writes a ledger row, so MAX(ledger.id) is a cheap change counter.
The stream polls it (in a worker thread, so the event loop stays free) and emits
`event: ledger` with the new id; pages re-fetch their fragments on `sse:ledger`.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path

from borgata.books.queries import max_ledger_id
from borgata.db.connection import connect

KEEPALIVE_EVERY_S = 15.0


def read_ledger_head(db_path: Path) -> int:
    conn = connect(db_path)
    try:
        return max_ledger_id(conn)
    finally:
        conn.close()


def format_event(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


async def ledger_events(
    db_path: Path,
    *,
    poll_s: float,
    disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncGenerator[str]:
    """Yield an SSE `ledger` event each time MAX(ledger.id) changes, plus keepalive comments.

    Stops when `disconnected()` returns True (the client went away).
    """
    last = await asyncio.to_thread(read_ledger_head, db_path)
    quiet = 0.0
    while True:
        await asyncio.sleep(poll_s)
        if disconnected is not None and await disconnected():
            return
        head = await asyncio.to_thread(read_ledger_head, db_path)
        if head != last:
            last = head
            quiet = 0.0
            yield format_event("ledger", str(head))
            continue
        quiet += poll_s
        if quiet >= KEEPALIVE_EVERY_S:
            quiet = 0.0
            yield ": keepalive\n\n"
