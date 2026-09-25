"""Racket page: the Consigliere view. Flags, pause, jobs, sit-downs, hits, tick log (§13)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, Response

from borgata.books import actions, queries, raw, wiki
from borgata.books.web import back, db, editor_link, render, settings_of
from borgata.db import jobs as jobs_repo

router = APIRouter(prefix="/r/{racket_id}")

Checkbox = Annotated[str | None, Form()]


def _live(request: Request, racket_id: str, page: int) -> dict[str, Any]:
    """The parts of the racket page that refresh on every ledger change (no forms)."""
    size = settings_of(request).books.tick_log_page_size
    with db(request) as conn:
        racket = actions.get_racket(conn, racket_id)
        ticks, total = queries.tick_log(conn, racket_id, page=page, page_size=size)
        return {
            "racket": racket,
            "meta": queries.racket_meta(conn, racket_id),
            "jobs": jobs_repo.list_for_racket(conn, racket_id),
            "hits": queries.recent_hits(conn, racket_id),
            "sitdown_count": len(queries.open_sitdowns(conn, racket_id)),
            "ticks": ticks,
            "tick_total": total,
            "tick_page": page,
            "tick_pages": max(1, -(-total // size)),
        }


@router.get("", response_class=HTMLResponse)
def racket_page(
    request: Request, racket_id: str, page: Annotated[int, Query(ge=0)] = 0
) -> Response:
    settings = settings_of(request)
    ctx = _live(request, racket_id, page)
    racket = ctx["racket"]
    with db(request) as conn:
        ctx.update(
            sitdowns=queries.open_sitdowns(conn, racket_id),
            lint=queries.lint_findings(conn, racket_id),
        )
    ctx.update(
        raw_files=raw.list_raw(racket.dossier_path),
        pages=wiki.list_pages(racket.dossier_path),
        links={
            "racket": editor_link(settings, racket.racket_path),
            "dossier": editor_link(settings, racket.dossier_path),
        },
        upload_max_mb=settings.books.upload_max_mb,
    )
    return render(request, "racket.html", ctx)


@router.get("/fragments/live", response_class=HTMLResponse)
def live_fragment(
    request: Request, racket_id: str, page: Annotated[int, Query(ge=0)] = 0
) -> Response:
    return render(request, "_racket_live.html", _live(request, racket_id, page))


@router.post("/flags")
def set_flags(
    request: Request,
    racket_id: str,
    priority: Annotated[str, Form()],
    crew: Annotated[str, Form()],
    consigliere_crew: Annotated[str, Form()],
    deadline: Annotated[str, Form()] = "",
    associates: Annotated[str, Form()] = "",
    blessed: Checkbox = None,
    allow_escalation: Checkbox = None,
) -> Response:
    flags = actions.parse_flags(
        blessed=blessed is not None,
        priority=priority,
        crew=crew,
        consigliere_crew=consigliere_crew,
        allow_escalation=allow_escalation is not None,
        deadline=deadline,
        associates=associates,
    )
    with db(request) as conn:
        actions.set_flags(conn, racket_id, flags)
    return back(f"/r/{racket_id}")


@router.post("/pause")
def pause(request: Request, racket_id: str) -> Response:
    with db(request) as conn:
        actions.set_paused(conn, racket_id, True)
    return back(f"/r/{racket_id}")


@router.post("/resume")
def resume(request: Request, racket_id: str) -> Response:
    with db(request) as conn:
        actions.set_paused(conn, racket_id, False)
    return back(f"/r/{racket_id}")


@router.post("/jobs")
def add_job(
    request: Request,
    racket_id: str,
    title: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
    priority: Annotated[int, Form()] = 3,
    critical: Checkbox = None,
) -> Response:
    with db(request) as conn:
        actions.add_job(
            conn,
            racket_id,
            title=title,
            description=description,
            priority=priority,
            critical=critical is not None,
        )
    return back(f"/r/{racket_id}")


@router.post("/sitdowns/{sitdown_id}/answer")
def answer_sitdown(
    request: Request, racket_id: str, sitdown_id: str, answer: Annotated[str, Form()]
) -> Response:
    with db(request) as conn:
        actions.answer_sitdown(conn, racket_id, sitdown_id, answer)
    return back(f"/r/{racket_id}")
