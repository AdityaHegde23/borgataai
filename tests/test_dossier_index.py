from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from borgata.dossier.index import page_names, rebuild, reindex_page, sync
from borgata.dossier.namespace import DossierError
from borgata.dossier.search import fts_query, neighbors, read_page, search
from tests.dossier_helpers import NS, hand_page, ledger_actions, make_dossier

pytestmark = pytest.mark.usefixtures("dossier_store")


@pytest.fixture
def wiki(tmp_path: Path) -> Path:
    wiki = make_dossier(tmp_path / "dossiers") / "wiki"
    hand_page(wiki, "context", "# Context\n\nA billing racket. See [[modules/invoices]].\n")
    hand_page(
        wiki,
        "modules/invoices",
        "# Invoices\n\nInvoices are generated nightly by the export job.\n"
        "Links: [[context]] and [[gotchas]].\n",
        summary="How invoices are made",
    )
    hand_page(wiki, "exports", "# Exports\n\nThe export job writes CSV files to the bucket.\n")
    return wiki


def _rows(db: sqlite3.Connection, table: str) -> list[tuple[object, ...]]:
    return [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3")]


def test_rebuild_indexes_pages_links_and_text(db: sqlite3.Connection, wiki: Path) -> None:
    assert rebuild(db, NS, wiki) == 5  # 3 pages + index + log
    assert page_names(db, NS) == ["context", "exports", "index", "log", "modules/invoices"]
    row = db.execute(
        "SELECT * FROM dossier_pages WHERE namespace = ? AND page = 'modules/invoices'", (NS,)
    ).fetchone()
    assert (row["title"], row["kind"], row["summary"]) == (
        "Invoices",
        "note",
        "How invoices are made",
    )
    assert row["tokens"] > 0 and len(row["sha"]) == 64
    assert "dossier_reindex" in ledger_actions(db)


def test_rebuild_is_idempotent(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    before = [_rows(db, t) for t in ("dossier_pages", "dossier_links", "dossier_fts")]
    rebuild(db, NS, wiki)
    after = [_rows(db, t) for t in ("dossier_pages", "dossier_links", "dossier_fts")]
    assert before == after


def test_reindex_page_is_incremental(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    assert reindex_page(db, NS, wiki, "exports") is False  # unchanged
    hand_page(wiki, "exports", "# Exports\n\nNow written as parquet.\n")
    assert reindex_page(db, NS, wiki, "exports") is True
    assert [h.page for h in search(db, NS, "parquet")] == ["exports"]
    (wiki / "exports.md").unlink()
    assert reindex_page(db, NS, wiki, "exports") is True
    assert "exports" not in page_names(db, NS)
    assert search(db, NS, "parquet") == []


def test_sync_picks_up_hand_edits_and_deletions(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    assert sync(db, NS, wiki) == []
    hand_page(wiki, "new-page", "# New\n\nfresh\n")
    (wiki / "exports.md").unlink()
    assert sync(db, NS, wiki) == ["exports", "new-page"]


def test_search_ranks_title_matches_first_with_snippets(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    hits = search(db, NS, "export")
    assert hits[0].page == "exports"  # title match beats body match (porter: export ~ exports)
    assert {h.page for h in hits} >= {"exports", "modules/invoices"}
    assert "[" in hits[0].snippet and "]" in hits[0].snippet
    assert search(db, NS, "invoices")[0].summary == "How invoices are made"


def test_search_falls_back_to_any_term(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    assert search(db, NS, "parquet invoices")[0].page == "modules/invoices"


@pytest.mark.parametrize(
    "query",
    ['"', "AND", "OR NOT", "(", "a:b", "*", "NEAR(", "", "   ", "'; DROP TABLE x; --", "ünïcode"],
)
def test_odd_queries_never_raise(db: sqlite3.Connection, wiki: Path, query: str) -> None:
    rebuild(db, NS, wiki)
    assert isinstance(search(db, NS, query), list)


def test_fts_query_quotes_terms_and_keeps_prefixes() -> None:
    assert fts_query('invoice* "AND" x:y') == '"invoice"* "AND" "x" "y"'
    assert fts_query("a b", any_term=True) == '"a" OR "b"'
    assert fts_query("!!!") is None


def test_search_limit(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    assert len(search(db, NS, "the", limit=1)) == 1


def test_neighbors_lists_links_backlinks_and_broken(db: sqlite3.Connection, wiki: Path) -> None:
    rebuild(db, NS, wiki)
    n = neighbors(db, NS, "modules/invoices")
    assert n.links == ["context", "gotchas"]
    assert n.backlinks == ["context"]
    assert n.missing == ["gotchas"]
    assert neighbors(db, NS, "[[context]]").backlinks == ["modules/invoices"]


def test_read_page_caps_size_and_refuses_paths(wiki: Path) -> None:
    assert read_page(wiki, "context").text.startswith("---")
    hand_page(wiki, "big", "x" * 500)
    capped = read_page(wiki, "big", max_chars=100)
    assert capped.truncated and capped.chars > 100 and len(capped.text) < 130
    (wiki / "log.md").write_text("# Log\n" + "- line\n" * 100 + "- last\n")
    assert read_page(wiki, "log", max_chars=50).text.endswith("- last\n")
    for bad in ("../raw/README", "/etc/passwd", "racket:other/context"):
        with pytest.raises(DossierError):
            read_page(wiki, bad)
    with pytest.raises(DossierError, match="no page"):
        read_page(wiki, "missing")
