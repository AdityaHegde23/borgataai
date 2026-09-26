"""GET /events: the Server-Sent Events stream that drives live fragments (§13)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from borgata.books.sse import ledger_events
from borgata.books.web import settings_of

router = APIRouter()


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    settings = settings_of(request)
    stream = ledger_events(
        settings.db_path, poll_s=settings.books.sse_poll_s, disconnected=request.is_disconnected
    )
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(stream, media_type="text/event-stream", headers=headers)
