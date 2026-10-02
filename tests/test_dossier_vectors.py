"""Hybrid dossier search: page vectors, BM25 + cosine, fallback, isolation (§7.4, Phase 7)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from borgata.agentshell import Budget
from borgata.consigliere.context import dossier_embedder
from borgata.dossier import vectors
from borgata.dossier.search import MIN_SCORE, combine, search
from borgata.dossier.tools import DossierTools
from borgata.embeddings import Embedder, EmbedError, FakeEmbedder, OllamaEmbedder
from borgata.plugins.registry import get_registry
from borgata.underboss.agent.context import UnderbossContext
from tests.conftest import Family
from tests.dossier_helpers import hand_page, make_dossier, no_secrets

# Words the fake embedder treats as one concept, so "signin" is close to a page about
# authentication and credentials although BM25 sees no shared word.
AUTH = {w: "auth" for w in ("signin", "authentication", "authenticate", "credentials")}

AUTH_BODY = "# Authentication\n\nUsers authenticate with credentials.\n"
EXPORT_BODY = "# Exports\n\nThe export job writes CSV files to the bucket.\n"
INVOICE_BODY = "# Invoices\n\nInvoices are generated nightly by the export job.\n"


class Down(FakeEmbedder):
    """An embedder that fails until `up` is set, like Ollama being stopped."""

    def __init__(self) -> None:
        super().__init__(dim=256, aliases=AUTH)
        self.up = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.up:
            raise EmbedError("ollama embed failed: connection refused")
        return super().embed(texts)


class Short(FakeEmbedder):
    """Returns no vectors at all: a malformed answer."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        return []


def fake() -> FakeEmbedder:
    return FakeEmbedder(dim=256, aliases=AUTH)


def tools(
    db: sqlite3.Connection, root: Path, racket_id: str = "demo", embedder: Embedder | None = None
) -> DossierTools:
    return DossierTools(
        db,
        f"racket:{racket_id}",
        make_dossier(root, racket_id),
        no_secrets,
        actor=f"consigliere:{racket_id}",
        embedder=embedder,
    )


def write(t: DossierTools, page: str, body: str, summary: str = "a page") -> None:
    t.update_page(page, body, ["hit:h1"], kind="note", summary=summary)


def vector_rows(db: sqlite3.Connection, namespace: str) -> dict[str, str]:
    rows = db.execute(
        "SELECT page, sha FROM dossier_vectors WHERE namespace = ? ORDER BY page", (namespace,)
    )
    return {r["page"]: r["sha"] for r in rows}


def page_sha(db: sqlite3.Connection, namespace: str, page: str) -> str:
    row = db.execute(
        "SELECT sha FROM dossier_pages WHERE namespace = ? AND page = ?", (namespace, page)
    ).fetchone()
    return row["sha"]


# -- embedding on write / sync / rebuild ---------------------------------------------------


def test_write_embeds_the_page_but_not_index_or_log(db: sqlite3.Connection, tmp_path: Path) -> None:
    embedder = fake()
    t = tools(db, tmp_path / "dossiers", embedder=embedder)
    write(t, "modules/auth", AUTH_BODY, summary="Credential checks")
    ns = "racket:demo"
    assert vector_rows(db, ns) == {"modules/auth": page_sha(db, ns, "modules/auth")}
    row = db.execute("SELECT model, dim FROM dossier_vectors").fetchone()
    assert (row["model"], row["dim"]) == ("fake-hash", 256)
    [text] = embedder.texts
    assert "Authentication" in text
    assert "Credential checks" in text and "Users authenticate" in text


def test_embed_text_is_trimmed() -> None:
    assert len(vectors.page_text("T", "s", "x" * 50_000)) == vectors.MAX_TEXT_CHARS


def test_unchanged_pages_are_not_re_embedded(db: sqlite3.Connection, tmp_path: Path) -> None:
    embedder = fake()
    t = tools(db, tmp_path / "dossiers", embedder=embedder)
    write(t, "modules/auth", AUTH_BODY)
    write(t, "exports", EXPORT_BODY)
    assert len(embedder.texts) == 2  # each write embeds only its own (new) page
    t.sync()
    t.rebuild()  # vectors are keyed by content sha, so a rebuild keeps them
    assert len(embedder.texts) == 2

    hand_page(t_wiki(tmp_path), "exports", "# Exports\n\nNow written as parquet.\n")
    assert t.sync() == ["exports"]
    assert len(embedder.texts) == 3 and "parquet" in embedder.texts[-1]
    ns = "racket:demo"
    assert vector_rows(db, ns)["exports"] == page_sha(db, ns, "exports")


def t_wiki(tmp_path: Path) -> Path:
    return tmp_path / "dossiers" / "demo" / "wiki"


def test_vectors_are_removed_with_their_pages(db: sqlite3.Connection, tmp_path: Path) -> None:
    t = tools(db, tmp_path / "dossiers", embedder=fake())
    write(t, "modules/auth", AUTH_BODY)
    write(t, "exports", EXPORT_BODY)
    (t_wiki(tmp_path) / "exports.md").unlink()
    lexical_only = tools(db, tmp_path / "dossiers")  # removal needs no embedder
    lexical_only.sync()
    assert set(vector_rows(db, "racket:demo")) == {"modules/auth"}


def test_changed_page_drops_its_stale_vector_without_an_embedder(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    write(tools(db, tmp_path / "dossiers", embedder=fake()), "exports", EXPORT_BODY)
    hand_page(t_wiki(tmp_path), "exports", "# Exports\n\nParquet now.\n")
    tools(db, tmp_path / "dossiers").sync()
    assert vector_rows(db, "racket:demo") == {}  # stale content never ranks


def test_embedder_failure_never_breaks_a_write_and_is_retried(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    embedder = Down()
    t = tools(db, tmp_path / "dossiers", embedder=embedder)
    write(t, "modules/auth", AUTH_BODY)  # no exception
    write(t, "exports", EXPORT_BODY)
    assert vector_rows(db, "racket:demo") == {}
    assert [h.page for h in t.search("export")] == ["exports"]  # lexical still works

    embedder.up = True
    t.sync()  # nothing changed on disk, but the missing vectors are caught up
    assert set(vector_rows(db, "racket:demo")) == {"exports", "modules/auth"}


def test_malformed_embedder_answer_is_a_failure_too(db: sqlite3.Connection, tmp_path: Path) -> None:
    t = tools(db, tmp_path / "dossiers", embedder=Short())
    write(t, "exports", EXPORT_BODY)
    assert vector_rows(db, "racket:demo") == {}
    [hit] = t.search("export")
    assert hit.page == "exports" and hit.score < 0  # plain BM25


# -- hybrid search --------------------------------------------------------------------------


@pytest.fixture
def wiki_tools(db: sqlite3.Connection, tmp_path: Path) -> DossierTools:
    t = tools(db, tmp_path / "dossiers", embedder=fake())
    write(t, "modules/auth", AUTH_BODY, summary="Credential checks")
    write(t, "exports", EXPORT_BODY, summary="Where exports go")
    write(t, "modules/invoices", INVOICE_BODY, summary="How invoices are made")
    return t


def test_hybrid_finds_a_paraphrase_bm25_misses(
    db: sqlite3.Connection, wiki_tools: DossierTools
) -> None:
    assert search(db, "racket:demo", "signin") == []  # no shared word
    [top, *rest] = wiki_tools.search("signin")
    assert top.page == "modules/auth"
    assert (
        top.summary == "Credential checks" and top.snippet == "Users authenticate with credentials."
    )
    assert MIN_SCORE <= top.score <= 1.0
    assert all(h.page != "modules/auth" for h in rest)


def test_hybrid_keeps_lexical_ranking_for_exact_terms(wiki_tools: DossierTools) -> None:
    hits = wiki_tools.search("export job")
    pages = [h.page for h in hits]
    assert set(pages) == {"exports", "modules/invoices"}
    assert hits[0].score >= hits[-1].score  # best first, higher is better
    assert all(0 < h.score <= 1 for h in hits)
    assert all("[" in h.snippet for h in hits)  # lexical hits keep the FTS snippet


def test_unrelated_query_returns_nothing_with_an_embedder(wiki_tools: DossierTools) -> None:
    assert wiki_tools.search("zebra giraffe") == []


def test_semantic_failure_at_query_time_falls_back_to_lexical(
    db: sqlite3.Connection, wiki_tools: DossierTools
) -> None:
    plain = search(db, "racket:demo", "export job")
    assert search(db, "racket:demo", "export job", embedder=Down()) == plain
    assert search(db, "racket:demo", "export job", embedder=Short(dim=256)) == plain


@pytest.mark.parametrize("query", ["", "   ", '"', "(*) OR AND NOT", "NEAR(x", "title:secret", "*"])
def test_odd_queries_never_raise(wiki_tools: DossierTools, query: str) -> None:
    assert isinstance(wiki_tools.search(query), list)


def test_combination_math() -> None:
    lexical = [("a", -2.0), ("b", -1.0)]  # FTS5 bm25: lower is better
    semantic = [("b", 0.9), ("c", 0.6), ("d", 0.1), ("a", -0.5)]
    ranked = combine(lexical, semantic)
    assert [p for p, _ in ranked] == ["b", "a", "c"]  # d: 0.04 < MIN_SCORE
    scores = dict(ranked)
    assert scores["a"] == pytest.approx(0.6)  # best lexical, negative cosine clipped to 0
    assert scores["b"] == pytest.approx(0.6 * 0.5 + 0.4 * 0.9)
    assert scores["c"] == pytest.approx(0.4 * 0.6)
    assert combine([], [("x", 1.7)]) == [("x", pytest.approx(0.4))]  # cosine clipped to 1
    assert combine([("z", -0.4)], []) == [("z", pytest.approx(0.6))]
    assert combine([("w", 0.0)], []) == [("w", pytest.approx(0.6))]  # degenerate best


def test_threshold_drops_weak_lexical_hits() -> None:
    # a weak lexical match (a third of the best) with no semantic support falls under 0.2
    ranked = combine([("strong", -3.0), ("weak", -0.9)], [])
    assert [p for p, _ in ranked] == ["strong"]


# -- isolation -------------------------------------------------------------------------------


def test_namespaces_never_see_each_others_pages(db: sqlite3.Connection, tmp_path: Path) -> None:
    root = tmp_path / "dossiers"
    alpha = tools(db, root, "alpha", embedder=fake())
    beta = tools(db, root, "beta", embedder=fake())
    write(alpha, "exports", EXPORT_BODY)
    write(beta, "modules/auth", AUTH_BODY, summary="Credential checks")
    write(beta, "secrets-of-beta", "# Beta only\n\nThe export job of beta, authentication.\n")

    # D-037: each dossier has its own index.db; reading one means binding it.
    assert set(vector_rows(alpha._store(), "racket:alpha")) == {"exports"}
    assert set(vector_rows(beta._store(), "racket:beta")) == {"modules/auth", "secrets-of-beta"}
    for query in ("signin", "authentication credentials", "beta", "export job", "Beta only"):
        pages = {h.page for h in alpha.search(query)}
        assert pages <= {"exports"}, query
    embedder = fake()
    assert {
        p for p, _ in vectors.similar(alpha._store(), "racket:alpha", "signin", embedder, limit=50)
    } <= {"exports"}
    # Beta still finds its own page by meaning.
    assert beta.search("signin")[0].page == "modules/auth"
    # Rebuilding or syncing one namespace leaves the other's vectors alone.
    alpha.rebuild()
    alpha.sync()
    assert set(vector_rows(beta._store(), "racket:beta")) == {"modules/auth", "secrets-of-beta"}


# -- wiring -----------------------------------------------------------------------------------


def test_contexts_build_the_local_embedder_only_when_semantic(family: Family) -> None:
    assert dossier_embedder(family.settings) is None  # tests keep semantic off
    on = family.settings.model_copy(
        update={
            "old_jobs": family.settings.old_jobs.model_copy(
                update={"semantic": True, "embed_url": "http://127.0.0.1:1", "embed_model": "m"}
            )
        }
    )
    embedder = dossier_embedder(on)
    assert isinstance(embedder, OllamaEmbedder)
    assert (embedder.url, embedder.model) == ("http://127.0.0.1:1", "m")

    reg = get_registry()
    off_ctx = UnderbossContext(family.db, family.settings, reg, "h-1", Budget(5, 1000, 60))
    assert off_ctx.dossier.embedder is None
    on_ctx = UnderbossContext(family.db, on, reg, "h-2", Budget(5, 1000, 60))
    assert isinstance(on_ctx.dossier.embedder, OllamaEmbedder)  # constructed, not called


# -- live -------------------------------------------------------------------------------------


@pytest.mark.live
def test_ollama_hybrid_dossier_search(db: sqlite3.Connection, tmp_path: Path) -> None:
    embedder = OllamaEmbedder()
    t = tools(db, tmp_path / "dossiers", embedder=embedder)
    write(
        t,
        "modules/auth",
        "# Authentication\n\nUsers prove who they are with a password and a one-time code.\n",
        summary="How users authenticate",
    )
    write(t, "exports", EXPORT_BODY, summary="Where exports go")
    write(t, "modules/invoices", INVOICE_BODY, summary="How invoices are made")
    assert set(vector_rows(db, "racket:demo")) == {"exports", "modules/auth", "modules/invoices"}
    assert search(db, "racket:demo", "sign in") == []
    hits = t.search("how do people sign in")
    assert hits and hits[0].page == "modules/auth"
