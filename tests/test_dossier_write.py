from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from borgata.dossier.namespace import DossierError
from borgata.dossier.pages import parse_page
from borgata.dossier.search import search
from borgata.dossier.write import WriteResult, index_entries, write_page
from tests.dossier_helpers import NS, ledger_actions, make_dossier, no_secrets

pytestmark = pytest.mark.usefixtures("dossier_store")

BODY = "# Auth\n\nTokens come from [[modules/session]].\n"


@pytest.fixture
def wiki(tmp_path: Path) -> Path:
    return make_dossier(tmp_path / "dossiers") / "wiki"


def _write(
    db: sqlite3.Connection, wiki: Path, page: str = "modules/auth", **kw: Any
) -> WriteResult:
    args: dict[str, Any] = {
        "content": BODY,
        "sources": ["raw/spec.md"],
        "scanner": no_secrets,
        "actor": "consigliere:demo",
        "kind": "module",
        "summary": "The auth module",
    }
    args.update(kw)
    return write_page(db, NS, wiki, page, **args)


def test_write_fills_frontmatter_index_log_and_reindexes(
    db: sqlite3.Connection, wiki: Path
) -> None:
    result = _write(db, wiki)
    assert result.created and result.broken_links == ("modules/session",)
    page = parse_page("modules/auth", (wiki / "modules" / "auth.md").read_text())
    assert (page.kind, page.summary, page.sources) == (
        "module",
        "The auth module",
        ("raw/spec.md",),
    )
    assert page.updated and page.updated.endswith("Z")
    assert index_entries((wiki / "index.md").read_text()) == {"modules/auth": "The auth module"}
    last = (wiki / "log.md").read_text().splitlines()[-1]
    assert re.fullmatch(r"- \d{4}-\d\d-\d\dT[\d:.]+Z write modules/auth \(1 sources\)", last)
    assert [h.page for h in search(db, NS, "tokens")] == ["modules/auth"]
    assert ledger_actions(db)[-1] == "dossier_write"
    row = db.execute("SELECT actor, racket_id FROM ledger ORDER BY id DESC").fetchone()
    assert (row["actor"], row["racket_id"]) == ("consigliere:demo", "demo")


def test_rewrite_updates_in_place_and_index_stays_sorted(
    db: sqlite3.Connection, wiki: Path
) -> None:
    _write(db, wiki, "zeta", summary="Z page")
    _write(db, wiki, "alpha", summary="A page")
    result = _write(db, wiki, "zeta", summary="Z page, revised")
    assert not result.created
    text = (wiki / "index.md").read_text()
    assert text.startswith("# Index\n")  # the seed heading and comment are kept on top
    assert text.splitlines()[-2:] == ["- [[alpha]] — A page", "- [[zeta]] — Z page, revised"]
    assert (wiki / "log.md").read_text().count(" write zeta ") == 2


def test_frontmatter_in_content_is_parsed_and_normalized(
    db: sqlite3.Connection, wiki: Path
) -> None:
    content = (
        "---\nkind: decision\nsummary: Why we chose X\nsources: [sitdown:s1]\n"
        "updated: 1999-01-01\nsecret_field: dropped\n---\n# Choice\n"
    )
    _write(db, wiki, "decisions/x", content=content, kind=None, summary=None, sources=["hit:h9"])
    page = parse_page("decisions/x", (wiki / "decisions" / "x.md").read_text())
    assert (page.kind, page.summary) == ("decision", "Why we chose X")
    assert page.sources == ("hit:h9", "sitdown:s1")
    assert page.updated and not page.updated.startswith("1999")
    assert page.meta is not None and "secret_field" not in page.meta


def test_index_md_is_created_if_missing(db: sqlite3.Connection, wiki: Path) -> None:
    (wiki / "index.md").unlink()
    (wiki / "log.md").unlink()
    _write(db, wiki, "context")
    assert "- [[context]] — The auth module" in (wiki / "index.md").read_text()
    assert (wiki / "log.md").read_text().startswith("# Log\n")


@pytest.mark.parametrize(
    "page", ["../escape", "/etc/passwd", "a/b/c", "Racket", "racket:other/x", "..", "", "x/../y"]
)
def test_page_name_guard(db: sqlite3.Connection, wiki: Path, page: str) -> None:
    with pytest.raises(DossierError, match="bad page name"):
        _write(db, wiki, page)


@pytest.mark.parametrize("page", ["index", "log", "index.md"])
def test_index_and_log_are_kept_by_code(db: sqlite3.Connection, wiki: Path, page: str) -> None:
    before = (wiki / "index.md").read_text()
    with pytest.raises(DossierError, match="kept by code"):
        _write(db, wiki, page)
    assert (wiki / "index.md").read_text() == before


def test_size_cap_refuses_and_asks_to_split(db: sqlite3.Connection, wiki: Path) -> None:
    with pytest.raises(DossierError, match="Split it"):
        _write(db, wiki, "big", content="# Big\n" + "word " * 1300)
    assert not (wiki / "big.md").exists()
    _write(db, wiki, "big", content="# Big\n" + "word " * 1300, max_chars=10_000)


@pytest.mark.parametrize(
    "link",
    [
        "[[../other/wiki/x]]",
        "[[/etc/passwd]]",
        "[[racket:other/context]]",
        "[x](../../other/wiki/context.md)",
        "[x](/Users/don/secret.md)",
        "[x](file:///etc/passwd)",
        "[x](~/notes.md)",
    ],
)
def test_links_must_stay_in_the_namespace(db: sqlite3.Connection, wiki: Path, link: str) -> None:
    with pytest.raises(DossierError, match="links must stay"):
        _write(db, wiki, "p", content=f"# P\n{link}\n")


def test_safe_links_are_allowed(db: sqlite3.Connection, wiki: Path) -> None:
    content = (
        "# P\n[[context]] [[modules/a|A]] [[index]] [d](https://example.com) [s](#top) [r](x.md)\n"
    )
    assert _write(db, wiki, "p", content=content).broken_links == ("context", "modules/a")


@pytest.mark.parametrize(
    ("sources", "match"),
    [
        ([], "sources are required"),
        ([""], "bad source"),
        (["a\nb"], "bad source"),
        (["raw/../../etc/passwd"], "inside raw"),
    ],
)
def test_sources_guard(db: sqlite3.Connection, wiki: Path, sources: list[str], match: str) -> None:
    with pytest.raises(DossierError, match=match):
        _write(db, wiki, sources=sources)


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"kind": None}, "kind is required"),
        ({"kind": "Not A Kind"}, "bad kind"),
        ({"summary": None}, "summary is required"),
        ({"summary": "x" * 300}, "too long"),
        ({"content": "---\nkind: [oops\n---\nbody"}, "valid YAML"),
    ],
)
def test_kind_summary_and_frontmatter_guards(
    db: sqlite3.Connection, wiki: Path, kw: dict[str, Any], match: str
) -> None:
    with pytest.raises(DossierError, match=match):
        _write(db, wiki, **kw)


def test_omerta_findings_refuse_the_write_without_echoing(
    db: sqlite3.Connection, wiki: Path
) -> None:
    def scanner(text: str) -> list[str]:
        return ["generic-api-key: sk-live-123"] if "sk-live" in text else []

    with pytest.raises(DossierError, match="Omertà") as err:
        _write(db, wiki, content="# Keys\nkey = sk-live-123\n", scanner=scanner)
    assert "sk-live" not in str(err.value)
    assert not (wiki / "modules" / "auth.md").exists()
    assert "modules/auth" not in (wiki / "index.md").read_text()
    with pytest.raises(DossierError, match="Omertà"):
        _write(db, wiki, summary="uses sk-live-123", scanner=scanner)  # frontmatter scanned too


def test_symlinked_folder_cannot_redirect_a_write(
    db: sqlite3.Connection, wiki: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (wiki / "modules").symlink_to(outside)
    with pytest.raises(DossierError, match="outside the wiki"):
        _write(db, wiki, "modules/auth")
    assert list(outside.iterdir()) == []
