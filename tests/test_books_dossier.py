"""The Books dossier: uploads into raw/ and the wiki with links and backlinks (§7.4, §13)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from borgata.books import raw, wiki
from borgata.config import BooksSettings, Settings
from tests.books_support import Books, make_books
from tests.conftest import MIGRATIONS, MakeRepo


@pytest.fixture
def books(settings: Settings, make_repo: MakeRepo) -> Books:
    return make_books(settings, make_repo, "alpha")


def _raw(books: Books) -> Path:
    return Path(books.racket()["dossier_path"]) / "raw"


def _wiki(books: Books) -> Path:
    return Path(books.racket()["dossier_path"]) / "wiki"


def _upload(books: Books, name: str, data: bytes = b"hello") -> int:
    files = {"files": (name, io.BytesIO(data), "application/octet-stream")}
    return books.post("/r/alpha/raw", files=files).status_code


def test_upload_never_overwrites(books: Books) -> None:
    assert _upload(books, "brief.pdf", b"one") == 303
    assert _upload(books, "brief.pdf", b"two") == 303
    assert _upload(books, "brief.pdf", b"three") == 303
    folder = _raw(books)
    assert (folder / "brief.pdf").read_bytes() == b"one"
    assert (folder / "brief-1.pdf").read_bytes() == b"two"
    assert (folder / "brief-2.pdf").read_bytes() == b"three"
    assert books.payloads("raw_added") == [
        {"file": "brief.pdf"},
        {"file": "brief-1.pdf"},
        {"file": "brief-2.pdf"},
    ]
    assert json.loads(books.ledger("raw_added")[1]["detail"]) == {"file": "brief-1.pdf", "bytes": 3}
    assert "brief-2.pdf" in books.get("/r/alpha").text


def test_upload_several_files(books: Books) -> None:
    files = [
        ("files", ("a.md", io.BytesIO(b"a"), "text/markdown")),
        ("files", ("b.md", io.BytesIO(b"b"), "text/markdown")),
    ]
    assert books.post("/r/alpha/raw", files=files).status_code == 303
    assert len(books.whispers("raw_added")) == 2


@pytest.mark.parametrize(
    "name", ["../escape.txt", "..", "sub/dir.txt", "..\\win.txt", ".hidden", ".env"]
)
def test_upload_rejects_bad_names(books: Books, name: str) -> None:
    assert _upload(books, name) == 400
    assert books.whispers("raw_added") == []
    dossier = Path(books.racket()["dossier_path"])
    assert not (dossier / "escape.txt").exists()
    assert sorted(p.name for p in _raw(books).iterdir()) == ["README.md"]


def test_upload_size_cap(tmp_path: Path, make_repo: MakeRepo) -> None:
    settings = Settings(
        home=tmp_path, migrations_dir=MIGRATIONS, books=BooksSettings(upload_max_mb=1)
    )
    books = make_books(settings, make_repo, "alpha")
    assert _upload(books, "big.bin", b"x" * (1024 * 1024 + 1)) == 400
    assert not (_raw(books) / "big.bin").exists()
    assert _upload(books, "ok.bin", b"x" * 1024) == 303


def test_raw_helpers(tmp_path: Path) -> None:
    assert raw.free_name(tmp_path, "notes") == "notes"
    (tmp_path / "notes").write_text("x")
    (tmp_path / "notes-1").write_text("x")
    assert raw.free_name(tmp_path, "notes") == "notes-2"
    (tmp_path / "a.tar.gz").write_text("x")
    assert raw.free_name(tmp_path, "a.tar.gz") == "a.tar-1.gz"
    with pytest.raises(raw.UploadError):
        raw.check_name("")
    with pytest.raises(raw.UploadError):
        raw.check_name("x" * 201)
    with pytest.raises(raw.UploadError):
        raw.check_name("a\x01b")


def _page(books: Books, name: str, text: str) -> None:
    (_wiki(books) / f"{name}.md").write_text(text)


def test_wiki_links_and_backlinks(books: Books) -> None:
    _page(
        books,
        "context",
        "---\nkind: context\nsummary: What alpha is for\n---\n"
        "# Context\n\nSee [[architecture]], [[gotchas|the gotchas]] and [[nowhere]].\n\n"
        "<script>alert(1)</script>\n",
    )
    _page(books, "architecture", "# Architecture\n\nBack to [[context#goals]].\n")
    _page(books, "gotchas", "No links here.\n")

    page = books.get("/r/alpha/wiki/context")
    assert page.status_code == 200
    html = page.text
    assert '<a class="wikilink" href="/r/alpha/wiki/architecture">architecture</a>' in html
    assert '<a class="wikilink" href="/r/alpha/wiki/gotchas">the gotchas</a>' in html
    assert '<a class="wikilink missing" href="/r/alpha/wiki/nowhere">nowhere</a>' in html
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "What alpha is for" in html  # frontmatter shown, not rendered as markdown
    assert "kind: context" not in html

    arch = books.get("/r/alpha/wiki/architecture").text
    assert 'href="/r/alpha/wiki/context">context</a></li>' in arch  # backlink from context
    assert wiki.backlinks(Path(books.racket()["dossier_path"]), "gotchas") == ["context"]
    assert wiki.backlinks(Path(books.racket()["dossier_path"]), "context") == ["architecture"]

    missing = books.get("/r/alpha/wiki/nowhere")
    assert missing.status_code == 404 and "Create" in missing.text


def test_wiki_edit(books: Books) -> None:
    assert "index" in books.get("/r/alpha").text
    edit = books.get("/r/alpha/wiki/index/edit")
    assert edit.status_code == 200 and "# Index" in edit.text
    res = books.post("/r/alpha/wiki/decisions", {"text": "# Decisions\r\n\n- [[index]]\r\n"})
    assert res.status_code == 303 and res.headers["location"] == "/r/alpha/wiki/decisions"
    assert (_wiki(books) / "decisions.md").read_text() == "# Decisions\n\n- [[index]]\n"
    assert books.payloads("wiki_edited") == [{"page": "decisions"}]
    assert books.ledger("wiki_edited")[0]["actor"] == "don"
    assert "decisions" in books.get("/r/alpha/wiki/index").text  # new backlink


@pytest.mark.parametrize("name", ["..", ".hidden", "a.b", "-x"])
def test_wiki_rejects_bad_page_names(books: Books, name: str) -> None:
    # ".." is normalised away by the client (-> 405 on /r/alpha/wiki); the rest are refused.
    assert books.post(f"/r/alpha/wiki/{name}", {"text": "x"}).status_code in (400, 404, 405)
    assert books.whispers("wiki_edited") == []
    assert sorted(p.name for p in _wiki(books).iterdir()) == ["index.md", "log.md"]


def test_wiki_traversal_via_encoded_path(books: Books) -> None:
    res = books.post("/r/alpha/wiki/..%2F..%2Fescape", {"text": "x"})
    assert res.status_code in (400, 404)
    assert not (Path(books.racket()["dossier_path"]).parent / "escape.md").exists()
    assert books.whispers("wiki_edited") == []


def test_wiki_edit_with_a_secret_is_refused(books: Books) -> None:
    from tests.vetting_fixtures import FAKE_KEY

    res = books.post(
        "/r/alpha/wiki/creds", {"text": f"# Creds\n\naws_access_key_id = {FAKE_KEY}\n"}
    )
    assert res.status_code != 303
    assert not (_wiki(books) / "creds.md").exists()
    assert books.whispers("wiki_edited") == []


def test_text_upload_with_a_secret_is_refused(books: Books) -> None:
    from tests.vetting_fixtures import FAKE_KEY

    assert _upload(books, "notes.txt", f"aws_access_key_id = {FAKE_KEY}\n".encode()) != 303
    assert not (_raw(books) / "notes.txt").exists()
    assert books.whispers("raw_added") == []
    assert _upload(books, "notes.txt", b"just business notes\n") == 303
