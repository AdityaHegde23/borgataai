"""Hits page: running and queued hits across every racket, with kill buttons (§13)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from borgata.books import actions, queries
from borgata.books.web import back, db, render

router = APIRouter()


@router.get("/hits", response_class=HTMLResponse)
def hits_page(request: Request) -> Response:
    with db(request) as conn:
        return render(request, "hits.html", {"hits": queries.live_hits(conn)})


@router.get("/fragments/hits", response_class=HTMLResponse)
def hits_fragment(request: Request) -> Response:
    with db(request) as conn:
        return render(request, "_hits.html", {"hits": queries.live_hits(conn)})


@router.post("/hits/{hit_id}/kill")
def kill(request: Request, hit_id: str) -> Response:
    """Whisper `kill_hit`; the engine does the killing."""
    with db(request) as conn:
        actions.kill_hit(conn, hit_id)
    return back("/hits")
