"""Home: the Underboss view. Add racket, Morning Word, the board, family controls (§13)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, Response

from borgata.books import actions, folders, queries
from borgata.books.web import back, db, render
from borgata.plugins.registry import get_registry
from borgata.recruiter import Draft, EnlistError, enlist, survey

router = APIRouter()


def _home(request: Request, **extra: Any) -> dict[str, Any]:
    with db(request) as conn:
        return {
            "family": queries.family_view(conn),
            "family_sitdowns": queries.family_sitdowns(conn),
            "questions": queries.questions(conn),
            "ear": queries.audience_presence(conn),
            "rows": queries.board(conn),
            "trades": get_registry().names("trades"),
            "fronts": get_registry().names("fronts"),
            **extra,
        }


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> Response:
    return render(request, "home.html", _home(request))


@router.get("/fragments/board", response_class=HTMLResponse)
def board_fragment(request: Request) -> Response:
    with db(request) as conn:
        return render(request, "_board.html", {"rows": queries.board(conn)})


@router.get("/fragments/family", response_class=HTMLResponse)
def family_fragment(request: Request) -> Response:
    with db(request) as conn:
        shell = queries.shell(conn)
        return render(request, "_family.html", {"family": shell["family"], "shell": shell})


@router.get("/fragments/sidebar", response_class=HTMLResponse)
def sidebar_fragment(request: Request, at: str = "/") -> Response:
    """The live sidebar: rackets with their badges (refreshed on every ledger change)."""
    with db(request) as conn:
        return render(request, "_sidebar.html", {"shell": queries.shell(conn), "at": at})


@router.post("/rackets/survey", response_class=HTMLResponse)
def survey_racket(request: Request, path: Annotated[str, Form()]) -> Response:
    """Enter on the path box: draft the racket's fields for Don to confirm."""
    try:
        draft = survey(Path(path.strip()))
    except EnlistError as exc:
        ctx = _home(request, add_path=path, add_problems=exc.problems)
        return render(request, "home.html", ctx, status_code=400)
    return render(request, "home.html", _home(request, add_path=path, draft=_draft_form(draft)))


@router.post("/rackets/enlist", response_class=HTMLResponse)
def enlist_racket(
    request: Request,
    racket_path: Annotated[str, Form()],
    racket_id: Annotated[str, Form(alias="id")],
    name: Annotated[str, Form()],
    trade: Annotated[str, Form()],
    front: Annotated[str, Form()],
    base_branch: Annotated[str, Form()],
    init_git: Annotated[str | None, Form()] = None,
    start_now: Annotated[str | None, Form()] = None,
) -> Response:
    """Confirm the draft: re-survey (the draft may carry a manifest), apply Don's edits, enlist.

    `init_git`: a plain folder gets git set up (Don's explicit choice). `start_now`: bless it
    straight away so the Consigliere starts onboarding (building the wiki) on its next tick.
    """
    form = {
        "racket_path": racket_path,
        "id": racket_id.strip(),
        "name": name.strip(),
        "trade": trade,
        "front": front,
        "base_branch": base_branch.strip(),
        "notes": [],
        "from_manifest": False,
    }
    try:
        draft = survey(Path(racket_path))
        form["from_manifest"] = draft.from_manifest
        _apply_form(draft, form)
        with db(request) as conn:
            racket = enlist(conn, draft, get_registry(), init_git=bool(init_git))
            if start_now:
                actions.start_racket(conn, racket.id)
    except EnlistError as exc:
        ctx = _home(request, add_path=racket_path, draft=form, add_problems=exc.problems)
        return render(request, "home.html", ctx, status_code=400)
    return back(f"/r/{racket.id}?ok={quote('Racket enlisted')}#setup")


def _draft_form(draft: Draft) -> dict[str, Any]:
    f = draft.fields
    return {
        "racket_path": str(draft.racket_path),
        "needs_git": draft.needs_git,
        "id": f.get("id", ""),
        "name": f.get("name", ""),
        "trade": f.get("trade", "generic"),
        "front": f.get("front", ""),
        "base_branch": (f.get("git") or {}).get("base_branch", ""),
        "notes": draft.notes,
        "from_manifest": draft.from_manifest,
    }


def _apply_form(draft: Draft, form: dict[str, Any]) -> None:
    f = draft.fields
    for key in ("id", "name", "trade", "front"):
        f[key] = form[key]
    f["git"] = {**(f.get("git") or {}), "base_branch": form["base_branch"]}


@router.post("/family/lay-low")
def lay_low(
    request: Request,
    on: Annotated[str, Form()],
    now: Annotated[str, Form()] = "0",
) -> Response:
    with db(request) as conn:
        actions.set_lying_low(conn, on == "1", now=now == "1")
    return back("/")


@router.post("/family/sitdowns/{sitdown_id}")
def answer_family_sitdown(
    request: Request, sitdown_id: str, answer: Annotated[str, Form()]
) -> Response:
    with db(request) as conn:
        actions.answer_family_sitdown(conn, sitdown_id, answer)
    return back("/")


@router.get("/browse.json")
def browse(request: Request, path: str = "") -> Response:
    """Folder picker for Add racket: directories under Don's home only (browsers can't
    hand a local path to a page)."""
    from fastapi.responses import JSONResponse

    return JSONResponse(folders.listing(path))


@router.post("/family/audience")
def audience_mute(
    request: Request, muted: Annotated[str, Form()], next: Annotated[str, Form()] = "/"
) -> Response:
    if muted not in ("0", "1"):
        raise actions.BooksError("muted is 0 or 1")
    with db(request) as conn:
        actions.set_audience_muted(conn, muted == "1")
        if request.headers.get("HX-Request"):
            return render(
                request,
                "_ear_live.html",
                {
                    "ear": queries.audience_presence(conn),
                    "mute_next": "/jimmy" if next == "/jimmy" else "",
                },
            )
    return back("/jimmy" if next == "/jimmy" else "/")


@router.post("/ask")
def ask(request: Request, question: Annotated[str, Form()]) -> Response:
    with db(request) as conn:
        actions.ask_underboss(conn, question)
        if request.headers.get("HX-Request"):
            return render(request, "_questions.html", {"questions": queries.questions(conn)})
    return back("/")


@router.get("/fragments/audience", response_class=HTMLResponse)
def audience_fragment(request: Request) -> Response:
    with db(request) as conn:
        return render(request, "_audience.html", {"ear": queries.audience_presence(conn)})


@router.get("/fragments/questions", response_class=HTMLResponse)
def questions_fragment(request: Request) -> Response:
    with db(request) as conn:
        return render(request, "_questions.html", {"questions": queries.questions(conn)})


@router.post("/family/bank")
def bank(request: Request, state: Annotated[str, Form()]) -> Response:
    if state not in ("open", "closed"):
        raise actions.BooksError("the Bank is open or closed")
    with db(request) as conn:
        actions.set_bank(conn, state == "open")
    return back("/")
