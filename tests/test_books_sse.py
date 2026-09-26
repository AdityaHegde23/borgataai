"""Live updates: the SSE generator fires when the ledger grows (§13)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from borgata.books.sse import format_event, ledger_events, read_ledger_head
from borgata.config import Settings
from borgata.db import ledger
from borgata.db.connection import connect
from borgata.db.migrate import migrate
from tests.conftest import MIGRATIONS


def _migrated(settings: Settings) -> Path:
    conn = connect(settings.db_path)
    migrate(conn, MIGRATIONS)
    conn.close()
    return settings.db_path


def _write_ledger(db_path: Path) -> None:
    conn = connect(db_path)
    ledger.write(conn, "don", "test_event")
    conn.close()


def test_event_after_ledger_write(settings: Settings) -> None:
    db_path = _migrated(settings)

    async def run() -> str:
        events = ledger_events(db_path, poll_s=0.01)
        first = asyncio.ensure_future(anext(events))
        await asyncio.sleep(0.05)  # baseline taken, nothing new yet
        assert not first.done()
        await asyncio.to_thread(_write_ledger, db_path)
        event = await asyncio.wait_for(first, timeout=2)
        await events.aclose()
        return event

    event = asyncio.run(run())
    assert event == format_event("ledger", str(read_ledger_head(db_path)))
    assert event.startswith("event: ledger\ndata: ") and event.endswith("\n\n")


def test_stops_when_client_disconnects(settings: Settings) -> None:
    db_path = _migrated(settings)

    async def gone() -> bool:
        return True

    async def run() -> list[str]:
        return [e async for e in ledger_events(db_path, poll_s=0.01, disconnected=gone)]

    assert asyncio.run(asyncio.wait_for(run(), timeout=2)) == []
