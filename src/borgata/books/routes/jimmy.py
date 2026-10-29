"""The Jimmy tab: his voice turns stage by stage, his memory, and which engines he uses.

The only Books module that imports `borgata.audience` (docs/jimmy/README.md).
It reads; the one write is Don's choice of ear, mouth and brain.
"""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, Response

from borgata.audience import backends, monitor
from borgata.books import actions, queries
from borgata.books.web import back, db, render, settings_of

router = APIRouter()

# Past these a stage shows amber on the flow.
SLOW_MS = {"ear": 1500, "queue": 5000, "brain": 20000, "handoff": 1000, "mouth": 15000}


def _live(request: Request, q: str = "") -> dict[str, Any]:
    settings = settings_of(request)
    with db(request) as conn:
        want = backends.chosen(conn, settings)
        think = backends.thinks(conn, settings)
        data = monitor.board(conn, settings, want)
        ear = queries.audience_presence(conn)
    selected = next((t for t in data.turns if t.qid == q), data.turns[0] if data.turns else None)
    latest = data.turns[0] if data.turns else None
    glow = monitor.live_stage(ear.phase, latest) if selected is latest else ""
    return {
        "board": data,
        "ear": ear,
        "want": want,
        "think": think,
        "turn": selected,
        "glow": glow,
        "slow": SLOW_MS,
        "q": selected.qid if selected and selected is not latest else "",
    }


@router.get("/jimmy", response_class=HTMLResponse)
def jimmy_page(request: Request, q: str = "") -> Response:
    ctx = _live(request, q)
    ctx.update(
        ears=backends.EARS,
        mouths=backends.MOUTHS,
        brains=backends.BRAINS,
        lfm_model=settings_of(request).audience.lfm_model,
    )
    return render(request, "jimmy.html", ctx)


@router.get("/fragments/jimmy", response_class=HTMLResponse)
def jimmy_fragment(request: Request, q: str = "") -> Response:
    return render(request, "_jimmy_live.html", _live(request, q))


@router.post("/jimmy/setup")
def jimmy_setup(
    request: Request,
    ear: Annotated[str, Form()],
    mouth: Annotated[str, Form()],
    brain: Annotated[str, Form()],
    think: Annotated[str, Form()] = "0",
) -> Response:
    with db(request) as conn:
        try:
            backends.choose(conn, ear=ear, mouth=mouth, brain=brain, think=think == "1")
        except backends.BackendError as exc:
            raise actions.BooksError(str(exc)) from exc
    return back(f"/jimmy?ok={quote('Saved. The ear switches on its next pass.')}#setup")
