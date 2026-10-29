"""The Books app factory (docs/PROJECT.md §13).

FastAPI + Jinja2 + HTMX over the family's SQLite. The Books never run hits or agents:
they show state, and record Don's decisions as rows, ledger entries and whispers for the
Underboss engine to act on. Each request opens its own connection.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from borgata.books import guard
from borgata.books.actions import BooksError, NotFoundError
from borgata.books.raw import UploadError
from borgata.books.routes import dossier, events, hits, home, jimmy, racket
from borgata.books.routes import settings as settings_routes
from borgata.books.web import HERE, render
from borgata.books.wiki import WikiError
from borgata.config import Settings

log = structlog.get_logger(__name__)


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="The Books", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    for module in (home, racket, dossier, hits, jimmy, events, settings_routes):
        app.include_router(module.router)
    app.middleware("http")(_guard)
    for exc_type in (BooksError, UploadError, WikiError):
        app.add_exception_handler(exc_type, _refused)
    return app


async def _guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    reason = guard.refusal(request.method, dict(request.headers))
    if reason is not None:
        log.warning("books_request_refused", method=request.method, path=request.url.path)
        return PlainTextResponse(reason, status_code=403)
    return await call_next(request)


async def _refused(request: Request, exc: Exception) -> Response:
    status = 404 if isinstance(exc, NotFoundError) else 400
    return render(request, "error.html", {"message": str(exc)}, status_code=status)
