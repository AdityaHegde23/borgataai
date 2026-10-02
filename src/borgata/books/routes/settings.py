"""Family settings (D-049): how the agents think, outside any one racket."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, Response

from borgata import agent_route, keys
from borgata.books import actions
from borgata.books.web import back, db, render, settings_of
from borgata.db import family

router = APIRouter()
CREWS = ("local", "claude")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> Response:
    settings = settings_of(request)
    with db(request) as conn:
        ctx = {
            "underboss_crew": agent_route.underboss_crew(conn, settings),
            "default_consigliere_crew": family.get(conn, agent_route.DEFAULT_CONSIGLIERE_CREW)
            or "local",
            "access": agent_route.family_access(conn),
            "key_mask": keys.masked(keys.ANTHROPIC),
            "claude_model": settings.crews.claude.model,
            "api_model": settings.crews.claude.api_model,
            "local_model": settings.crews.local.model,
        }
    return render(request, "settings.html", ctx)


@router.post("/settings")
def save_settings(
    request: Request,
    underboss_crew: Annotated[str, Form()],
    default_consigliere_crew: Annotated[str, Form()],
    access: Annotated[str, Form()],
    api_key: Annotated[str, Form()] = "",
    remove_key: Annotated[str | None, Form()] = None,
) -> Response:
    if underboss_crew not in CREWS or default_consigliere_crew not in CREWS:
        raise actions.BooksError("a crew is local or claude")
    if access not in ("code", "api"):
        raise actions.BooksError("Claude access is Claude Code or API key")
    with db(request) as conn:
        actions.set_family_settings(
            conn,
            underboss_crew=underboss_crew,
            default_consigliere_crew=default_consigliere_crew,
            access=access,
        )
    actions.save_api_key(keys.ANTHROPIC, api_key, remove=remove_key is not None)
    return back(f"/settings?ok={quote('Settings saved')}")
