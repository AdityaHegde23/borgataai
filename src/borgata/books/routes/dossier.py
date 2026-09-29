"""A racket's dossier on the Books: drop files into raw/, browse and edit wiki pages (§7.4)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import IO, Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from borgata.books import actions, raw, wiki
from borgata.books.web import back, db, render, settings_of
from borgata.config import Settings

router = APIRouter(prefix="/r/{racket_id}")

_CHUNK = 1024 * 1024
_FORM_OVERHEAD = 1024 * 1024  # multipart boundaries and headers, on top of the file cap


def _racket_dossier(request: Request, racket_id: str) -> Path:
    with db(request) as conn:
        return actions.get_racket(conn, racket_id).dossier_path


@router.post("/raw")
async def upload_raw(request: Request, racket_id: str) -> Response:
    """Save each uploaded file into raw/ (never overwriting), then whisper `raw_added`."""
    settings = settings_of(request)
    cap = settings.books.upload_max_mb * 1024 * 1024
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > cap + _FORM_OVERHEAD:
        raise raw.UploadError(f"file is larger than {settings.books.upload_max_mb} MB")
    form = await request.form()
    uploads = [v for v in form.getlist("files") if isinstance(v, UploadFile)]
    if not uploads:
        raise raw.UploadError("choose a file to upload")
    for upload in uploads:
        await run_in_threadpool(_store, request, settings, racket_id, upload, cap)
    return back(f"/r/{racket_id}?ok=Uploaded#setup")


def _store(
    request: Request, settings: Settings, racket_id: str, upload: UploadFile, cap: int
) -> None:
    raw.check_name(upload.filename or "")
    dossier = _racket_dossier(request, racket_id)
    stored = raw.save_upload(dossier, upload.filename or "", _chunks(upload.file), cap)
    with db(request) as conn:
        actions.record_raw_added(conn, racket_id, stored.name, stored.size)


def _chunks(f: IO[bytes]) -> Iterator[bytes]:
    while chunk := f.read(_CHUNK):
        yield chunk


@router.get("/wiki/{page}", response_class=HTMLResponse)
def wiki_page(request: Request, racket_id: str, page: str) -> Response:
    wiki.check_page_name(page)
    dossier = _racket_dossier(request, racket_id)
    found = wiki.read_page(dossier, page, base_url=f"/r/{racket_id}/wiki")
    ctx = {
        "racket_id": racket_id,
        "name": page,
        "page": found,
        "pages": wiki.list_pages(dossier),
        "backlinks": wiki.backlinks(dossier, page),
    }
    return render(request, "wiki_page.html", ctx, status_code=200 if found else 404)


@router.get("/wiki/{page}/edit", response_class=HTMLResponse)
def wiki_edit(request: Request, racket_id: str, page: str) -> Response:
    path = wiki.page_path(_racket_dossier(request, racket_id), page)
    text = path.read_text(errors="replace") if path.is_file() else ""
    ctx = {"racket_id": racket_id, "name": page, "text": text, "exists": path.is_file()}
    return render(request, "wiki_edit.html", ctx)


@router.post("/wiki/{page}")
def wiki_save(
    request: Request, racket_id: str, page: str, text: Annotated[str, Form()] = ""
) -> Response:
    wiki.check_page_name(page)
    wiki.write_page(_racket_dossier(request, racket_id), page, text)
    with db(request) as conn:
        actions.record_wiki_edited(conn, racket_id, page)
    return back(f"/r/{racket_id}/wiki/{page}")
