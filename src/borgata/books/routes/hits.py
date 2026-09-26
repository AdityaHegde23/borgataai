"""Hits page: running and queued hits across every racket, with kill buttons (§13)."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from borgata.books import actions, hitlog, queries
from borgata.books.web import back, db, render, settings_of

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


def _hit_context(request: Request, hit_id: str) -> dict[str, object]:
    with db(request) as conn:
        hit = conn.execute("SELECT * FROM hits WHERE id = ?", (hit_id,)).fetchone()
        if hit is None:
            raise HTTPException(status_code=404, detail="no such hit")
        job = (
            conn.execute(
                "SELECT id, title, pr_url FROM jobs WHERE id = ?", (hit["job_id"],)
            ).fetchone()
            if hit["job_id"]
            else None
        )
        if hit["role"] == "capo":
            log = hitlog.capo_log(hit["log_path"], settings_of(request).hits_dir)
        else:
            log = hitlog.tick_log(conn, hit)
        result = json.loads(hit["result"]) if hit["result"] else {}
    return {
        "hit": hit,
        "job": job,
        "log": log,
        "result": result,
        "live": hit["status"] in ("queued", "running"),
    }


@router.get("/hits/{hit_id}", response_class=HTMLResponse)
def hit_page(request: Request, hit_id: str) -> Response:
    """One hit: its details and log (Capo stream, or an agent tick's tool calls)."""
    return render(request, "hit.html", _hit_context(request, hit_id))


@router.get("/fragments/hits/{hit_id}/log", response_class=HTMLResponse)
def hit_log_fragment(request: Request, hit_id: str) -> Response:
    return render(request, "_hit_log.html", _hit_context(request, hit_id))
