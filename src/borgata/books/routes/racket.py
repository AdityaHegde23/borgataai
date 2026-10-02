"""Racket page: the Consigliere view. Flags, pause, jobs, sit-downs, hits, tick log (§13)."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, Response

from borgata import agent_route, keys
from borgata.books import actions, queries, raw, review, state, wiki
from borgata.books.web import back, db, editor_link, render, settings_of
from borgata.db import jobs as jobs_repo
from borgata.plugins.registry import get_registry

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
            "board": queries.racket_board(conn, racket_id),
            "onboarding": queries.onboarding(conn, racket_id),
            "pickable": queries.open_jobs_for_picker(conn, racket_id),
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
    raw_files = raw.list_raw(racket.dossier_path)
    pages = wiki.list_pages(racket.dossier_path)
    real_raw = [f for f in raw_files if f.name != "README.md"]
    real_pages = [p for p in pages if p not in ("index", "log")]
    with db(request) as conn:
        ctx["setup"] = queries.setup_checklist(conn, racket, len(real_raw), len(real_pages))
        ctx["route"] = agent_route.for_consigliere(conn, settings, racket)
        ctx["family_access"] = agent_route.family_access(conn)
    ctx.update(
        raw_files=raw_files,
        pages=pages,
        links={
            "racket": editor_link(settings, racket.racket_path),
            "dossier": editor_link(settings, racket.dossier_path),
        },
        upload_max_mb=settings.books.upload_max_mb,
        fronts=get_registry().names("fronts"),
        has_api_key=keys.has_anthropic_key(),
        access=(racket.settings.get("claude") or {}).get("access") or "family",
        racket_key_mask=keys.masked(keys.racket_account(racket.id)),
    )
    return render(request, "racket.html", ctx)


@router.post("/open-folder")
def open_folder(request: Request, racket_id: str, which: Annotated[str, Form()]) -> Response:
    """Open the racket's dossier folder (raw/ or wiki/) or its repo in Finder."""
    import subprocess

    with db(request) as conn:
        racket = actions.get_racket(conn, racket_id)
    target = {
        "raw": racket.dossier_path / "raw",
        "wiki": racket.dossier_path / "wiki",
        "repo": racket.racket_path,
    }.get(which)
    if target is None or not target.exists():
        raise actions.BooksError("nothing to open")
    subprocess.run(["open", str(target)], check=False, timeout=10)
    return back(f"/r/{racket_id}?ok={quote('Opened in Finder')}#setup")


@router.get("/review/{job_id}", response_class=HTMLResponse)
def review_page(request: Request, racket_id: str, job_id: str) -> Response:
    """A local review: the job branch's commits and diff, with Merge and Send back."""
    with db(request) as conn:
        racket = actions.get_racket(conn, racket_id)
        job = conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND racket_id = ?", (job_id, racket_id)
        ).fetchone()
        wait_reason = state.get(conn, f"merge_wait:{job_id}")
    if job is None or not str(job["pr_url"] or "").startswith("local://"):
        raise actions.BooksError("no local review for that job")
    return render(
        request,
        "review.html",
        {
            "racket": racket,
            "job": job,
            "review": review.load(job["pr_url"]),
            "blockers": review.blockers(job["pr_url"]),
            "wait_reason": wait_reason,
        },
    )


@router.post("/review/{job_id}/merge")
def review_merge(request: Request, racket_id: str, job_id: str) -> Response:
    with db(request) as conn:
        job = conn.execute(
            "SELECT pr_url FROM jobs WHERE id = ? AND racket_id = ?", (job_id, racket_id)
        ).fetchone()
        if job is None or not str(job["pr_url"] or "").startswith("local://"):
            raise actions.BooksError("no local review for that job")
        review.merge(job["pr_url"])
        actions.local_review_decision(conn, racket_id, job_id, merged=True)
    return back(f"/r/{racket_id}?ok={quote('Merged')}#board")


@router.post("/review/{job_id}/send-back")
def review_send_back(
    request: Request, racket_id: str, job_id: str, feedback: Annotated[str, Form()]
) -> Response:
    with db(request) as conn:
        actions.local_review_decision(conn, racket_id, job_id, merged=False, feedback=feedback)
    return back(f"/r/{racket_id}?ok={quote('Sent back to the Consigliere')}#board")


@router.get("/fragments/kanban", response_class=HTMLResponse)
def kanban_fragment(request: Request, racket_id: str) -> Response:
    with db(request) as conn:
        racket = actions.get_racket(conn, racket_id)
        board = queries.racket_board(conn, racket_id)
        onboarding = queries.onboarding(conn, racket_id)
    return render(
        request, "_kanban.html", {"racket": racket, "board": board, "onboarding": onboarding}
    )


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
    author_name: Annotated[str, Form()] = "",
    author_email: Annotated[str, Form()] = "",
    front: Annotated[str, Form()] = "",
    work_branch: Annotated[str, Form()] = "",
    merging: Annotated[str, Form()] = "",
    claude_access: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
    remove_key: Annotated[str | None, Form()] = None,
) -> Response:
    flags = actions.parse_flags(
        work_branch=work_branch,
        # The switch only counts when the form carries it: a missing field changes nothing.
        # A form without the field changes nothing (an older page can't flip it).
        wait_for_me={"wait": True, "auto": False}.get(merging),
        front=front,
        fronts=tuple(get_registry().names("fronts")),
        author_name=author_name,
        author_email=author_email,
        blessed=blessed is not None,
        priority=priority,
        crew=crew,
        consigliere_crew=consigliere_crew,
        allow_escalation=allow_escalation is not None,
        deadline=deadline,
        associates=associates,
    )
    with db(request) as conn:
        changed = actions.set_flags(conn, racket_id, flags)
        if claude_access:
            changed += actions.set_claude_access(conn, racket_id, claude_access)
    actions.save_api_key(keys.racket_account(racket_id), api_key, remove=remove_key is not None)
    if api_key.strip() or remove_key is not None:
        changed.append("api_key")
    note = "Settings saved" if changed else "Nothing changed"
    if {"auto_merge", "work_branch"} & set(changed):
        with db(request) as conn:
            moved = actions.apply_auto_merge(conn, settings_of(request), racket_id)
        if moved:
            note += " · " + "; ".join(moved)[:300]
    return back(f"/r/{racket_id}?ok={quote(note)}#settings")


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, racket_id: str, job_id: str) -> Response:
    with db(request) as conn:
        racket = actions.get_racket(conn, racket_id)
        detail = queries.job_detail(conn, racket_id, job_id)
        pickable = queries.open_jobs_for_picker(conn, racket_id)
    if detail is None:
        raise actions.NotFoundError(f"no job {job_id!r} in {racket_id!r}")
    linked = {d["id"] for d in detail["deps"]} | {job_id}
    options = [p for p in pickable if p["id"] not in linked]
    return render(request, "_job.html", {"racket": racket, "link_options": options, **detail})


@router.post("/jobs/{job_id}/link")
def link_job(
    request: Request, racket_id: str, job_id: str, depends_on: Annotated[str, Form()]
) -> Response:
    with db(request) as conn:
        actions.link_job(conn, racket_id, job_id, depends_on)
    return job_detail(request, racket_id, job_id)


@router.post("/jobs/{job_id}/send-back")
def send_back_job(
    request: Request, racket_id: str, job_id: str, note: Annotated[str, Form()]
) -> Response:
    with db(request) as conn:
        actions.send_back_job(conn, racket_id, job_id, note)
    return back(f"/r/{racket_id}?ok={quote('Sent back to the Consigliere')}#board")


@router.post("/jobs/{job_id}/delete")
def delete_job(request: Request, racket_id: str, job_id: str) -> Response:
    with db(request) as conn:
        actions.delete_job(conn, racket_id, job_id)
    if request.headers.get("HX-Request"):
        return kanban_fragment(request, racket_id)
    return back(f"/r/{racket_id}?ok={quote('Task deleted')}#board")


@router.post("/pause")
def pause(request: Request, racket_id: str) -> Response:
    with db(request) as conn:
        actions.set_paused(conn, racket_id, True)
    return back(f"/r/{racket_id}?ok={quote('Paused')}#board")


@router.post("/resume")
def resume(request: Request, racket_id: str) -> Response:
    with db(request) as conn:
        actions.set_paused(conn, racket_id, False)
    return back(f"/r/{racket_id}?ok={quote('Resumed')}#board")


@router.post("/jobs")
def add_job(
    request: Request,
    racket_id: str,
    title: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
    priority: Annotated[int, Form()] = 3,
    critical: Checkbox = None,
    target_branch: Annotated[str, Form()] = "",
    depends_on: Annotated[list[str] | None, Form()] = None,
) -> Response:
    with db(request) as conn:
        actions.add_job(
            conn,
            racket_id,
            depends_on=depends_on or [],
            title=title,
            description=description,
            priority=priority,
            critical=critical is not None,
            target_branch=target_branch,
        )
    return back(f"/r/{racket_id}?ok={quote('Task added')}#board")


@router.post("/sitdowns/{sitdown_id}/dismiss")
def dismiss_sitdown(request: Request, racket_id: str, sitdown_id: str) -> Response:
    with db(request) as conn:
        actions.dismiss_sitdown(conn, racket_id, sitdown_id)
    return back(f"/r/{racket_id}?ok={quote('Question dismissed')}#sitdowns")


@router.post("/sitdowns/{sitdown_id}/answer")
def answer_sitdown(
    request: Request, racket_id: str, sitdown_id: str, answer: Annotated[str, Form()]
) -> Response:
    with db(request) as conn:
        actions.answer_sitdown(conn, racket_id, sitdown_id, answer)
    return back(f"/r/{racket_id}?ok={quote('Answer sent')}#sitdowns")
