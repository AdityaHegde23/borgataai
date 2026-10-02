"""Old jobs: per-racket index from git log and lexical/hybrid search (docs/PROJECT.md §12)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest

from borgata.db import rackets as rackets_repo
from borgata.dossier import store
from borgata.models import Racket
from borgata.old_jobs import lexical
from borgata.old_jobs.index import OldJobsError, index_racket, parse_log
from borgata.old_jobs.search import CONTRACT_INTRO, OldJob, format_for_contract, search_old_jobs
from borgata.old_jobs.semantic import EmbedError, FakeEmbedder
from borgata.plugins.registry import get_registry
from borgata.recruiter import enlist, survey
from tests.conftest import MINIMAL, MakeRepo


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), "-c", "user.name=don", "-c", "user.email=don@example.com"]
    return subprocess.run([*cmd, *args], capture_output=True, text=True, check=True).stdout


def commit(repo: Path, message: str, files: dict[str, str]) -> str:
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


class Shop:
    """A racket with a throwaway repo and a few past changes."""

    def __init__(self, db: sqlite3.Connection, repo: Path, racket_id: str) -> None:
        self.db, self.repo, self.id = db, repo, racket_id
        self.shas: dict[str, str] = {}

    @property
    def racket(self) -> Racket:
        racket = rackets_repo.get(self.db, self.id)
        assert racket is not None
        return racket

    def commit(self, key: str, message: str, files: dict[str, str]) -> str:
        self.shas[key] = commit(self.repo, message, files)
        return self.shas[key]

    def indexed(self) -> set[str]:
        rows = self.db.execute("SELECT sha FROM old_jobs WHERE racket_id = ?", (self.id,))
        return {r[0] for r in rows}


def make_shop(
    db: sqlite3.Connection,
    make_repo: MakeRepo,
    tmp_path: Path,
    racket_id: str = "demo",
    **manifest: Any,
) -> Shop:
    repo = make_repo(racket_id, manifest={**MINIMAL, "id": racket_id, **manifest})
    enlist(db, survey(repo), get_registry())
    return Shop(db, repo, racket_id)


@pytest.fixture
def shop(db: sqlite3.Connection, make_repo: MakeRepo, tmp_path: Path) -> Shop:
    s = make_shop(db, make_repo, tmp_path)
    s.commit(
        "sales",
        "feat: add sales pipeline\n\nCopy activity from the landing zone into staging.",
        {"adf/pipeline/sales_load.json": "{}"},
    )
    s.commit("customer", "feat: customer table", {"src/Database/Tables/Customer.sql": "x"})
    s.commit("readme", "docs: explain the setup", {"README.md": "hello"})
    s.commit(
        "orders",
        "feat: add orders pipeline and table",
        {"adf/pipeline/orders_load.json": "{}", "src/Database/Tables/Orders.sql": "y"},
    )
    return s


def _ledger(db: sqlite3.Connection, action: str) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM ledger WHERE action = ? ORDER BY id", (action,)).fetchall()


# --- indexing ------------------------------------------------------------------------------


def test_index_reads_every_commit_with_files_and_stats(shop: Shop) -> None:
    report = index_racket(shop.db, shop.racket)
    assert report.added == 4 and not report.rebuilt
    assert shop.indexed() == set(shop.shas.values())
    row = shop.db.execute("SELECT * FROM old_jobs WHERE sha = ?", (shop.shas["orders"],)).fetchone()
    assert json.loads(row["files"]) == [
        "adf/pipeline/orders_load.json",
        "src/Database/Tables/Orders.sql",
    ]
    assert row["subject"] == "feat: add orders pipeline and table"
    assert row["insertions"] == 2 and row["deletions"] == 0
    assert row["committed_at"].endswith("Z")
    [entry] = _ledger(shop.db, "old_jobs_indexed")
    assert entry["racket_id"] == "demo"
    assert json.loads(entry["detail"])["added"] == 4


def test_index_is_incremental(shop: Shop) -> None:
    index_racket(shop.db, shop.racket)
    assert index_racket(shop.db, shop.racket).added == 0
    new = shop.commit("invoice", "feat: invoice pipeline", {"adf/pipeline/invoice.json": "{}"})
    report = index_racket(shop.db, shop.racket)
    assert report.added == 1 and report.last_sha == new
    fts = shop.db.execute("SELECT COUNT(*) FROM old_jobs_fts WHERE racket_id = 'demo'")
    assert fts.fetchone()[0] == 5  # no duplicate FTS rows
    assert len(_ledger(shop.db, "old_jobs_indexed")) == 3


def test_max_commits_caps_one_run(shop: Shop) -> None:
    assert index_racket(shop.db, shop.racket, max_commits=2).added == 2
    assert shop.indexed() == {shop.shas["orders"], shop.shas["readme"]}


def test_merge_commits_are_skipped(shop: Shop) -> None:
    _git(shop.repo, "checkout", "-q", "-b", "feature")
    side = shop.commit("side", "feat: refund pipeline", {"adf/pipeline/refund.json": "{}"})
    _git(shop.repo, "checkout", "-q", "main")
    shop.commit("main2", "fix: tweak customer", {"src/Database/Tables/Customer.sql": "z"})
    _git(shop.repo, "merge", "-q", "--no-ff", "-m", "Merge branch 'feature'", "feature")
    merge = _git(shop.repo, "rev-parse", "HEAD").strip()
    index_racket(shop.db, shop.racket)
    assert side in shop.indexed()
    assert merge not in shop.indexed()


def test_sources_restrict_commits_and_files(
    db: sqlite3.Connection, make_repo: MakeRepo, tmp_path: Path
) -> None:
    s = make_shop(db, make_repo, tmp_path, "srcs", old_jobs={"sources": ["adf/"]})
    sales = s.commit("sales", "feat: sales", {"adf/pipeline/sales.json": "{}"})
    s.commit("db", "feat: table", {"src/Database/T.sql": "x"})
    both = s.commit("both", "feat: both", {"adf/p.json": "{}", "src/Database/U.sql": "y"})
    index_racket(db, s.racket)
    assert s.indexed() == {sales, both}
    files = db.execute("SELECT files FROM old_jobs WHERE sha = ?", (both,)).fetchone()[0]
    assert json.loads(files) == ["adf/p.json"]


def test_changing_sources_rebuilds_the_index(shop: Shop) -> None:
    index_racket(shop.db, shop.racket, embedder=FakeEmbedder())
    settings = {**shop.racket.settings, "old_jobs": {"sources": ["src/"]}}
    shop.db.execute("UPDATE rackets SET settings = ? WHERE id = ?", (json.dumps(settings), shop.id))
    report = index_racket(shop.db, shop.racket)
    assert report.rebuilt and report.added == 2
    assert shop.indexed() == {shop.shas["customer"], shop.shas["orders"]}
    vectors = shop.db.execute("SELECT COUNT(*) FROM old_job_vectors").fetchone()[0]
    assert vectors == 0  # old vectors dropped with their rows


def test_rewritten_history_is_rescanned(shop: Shop) -> None:
    index_racket(shop.db, shop.racket)
    _git(shop.repo, "reset", "-q", "--hard", shop.shas["customer"])
    new = shop.commit("redo", "feat: redo readme", {"README.md": "again"})
    report = index_racket(shop.db, shop.racket)
    assert report.added == 1 and new in shop.indexed()


def test_missing_base_branch_is_an_error(
    db: sqlite3.Connection, make_repo: MakeRepo, tmp_path: Path
) -> None:
    s = make_shop(db, make_repo, tmp_path, "nobase", git={"base_branch": "develop"})
    s.commit("one", "feat: one", {"a.txt": "a"})
    with pytest.raises(OldJobsError, match="develop"):
        index_racket(db, s.racket)


def test_parse_log_ignores_garbage_and_binary_stats() -> None:
    text = "noise\x1eabc\x1f1700000000\x1fsubj\x1fbody\x1f\n-\t-\timg.png\n3\t1\ta.py\n\x1ebroken"
    [c] = parse_log(text)
    assert c.sha == "abc" and c.files == ("img.png", "a.py")
    assert (c.insertions, c.deletions) == (3, 1)
    assert c.committed_at == "2023-11-14T22:13:20.000Z"


# --- lexical search --------------------------------------------------------------------------


def test_lexical_ranks_the_closest_change_first(shop: Shop) -> None:
    index_racket(shop.db, shop.racket)
    results = search_old_jobs(shop.db, "demo", "Add a pipeline to load sales data")
    assert results[0].sha == shop.shas["sales"]
    assert results[0].files == ("adf/pipeline/sales_load.json",)
    assert results[0].snippet == "Copy activity from the landing zone into staging."
    assert results[0].score == 1.0
    assert shop.shas["readme"] not in {r.sha for r in results}


def test_lexical_matches_file_paths(shop: Shop) -> None:
    index_racket(shop.db, shop.racket)
    [first, *_] = search_old_jobs(shop.db, "demo", "new table under Database/Tables")
    assert first.sha in {shop.shas["customer"], shop.shas["orders"]}


def test_k_limits_results(shop: Shop) -> None:
    index_racket(shop.db, shop.racket)
    assert len(search_old_jobs(shop.db, "demo", "pipeline table", k=1)) == 1
    assert len(search_old_jobs(shop.db, "demo", "pipeline table", k=0)) == 1  # clamped


@pytest.mark.parametrize(
    "query",
    [
        "",
        "   ",
        '"',
        "***",
        "NEAR(",
        "sales AND OR NOT",
        "col:sales",
        'sales" OR 1=1 --',
        "'; DROP TABLE old_jobs; --",
        "^sales*",
        "the a of",
        "\x00\x1f",
        "emoji 🚀 pipeline",
        "x" * 10_000,
        " ".join(f"w{i}" for i in range(500)),
    ],
)
def test_odd_queries_never_raise(shop: Shop, query: str) -> None:
    index_racket(shop.db, shop.racket)
    results = search_old_jobs(shop.db, "demo", query)
    assert isinstance(results, list)
    assert shop.db.execute("SELECT COUNT(*) FROM old_jobs").fetchone()[0] == 4


def test_unindexed_racket_returns_nothing(shop: Shop) -> None:
    assert search_old_jobs(shop.db, "demo", "sales pipeline") == []
    assert search_old_jobs(shop.db, "no-such-racket", "sales pipeline") == []


def test_query_terms_are_plain_words() -> None:
    assert lexical.query_terms('Add "sales" pipeline: NEAR(x) — the café') == [
        "add",
        "sales",
        "pipeline",
        "near",
        "cafe",
    ]


# --- hybrid search -------------------------------------------------------------------------


def test_semantic_index_embeds_missing_commits_once(shop: Shop) -> None:
    embedder = FakeEmbedder()
    index_racket(shop.db, shop.racket)
    report = index_racket(shop.db, shop.racket, embedder=embedder)
    assert report.embedded == 4
    assert index_racket(shop.db, shop.racket, embedder=embedder).embedded == 0
    row = shop.db.execute("SELECT dim, length(vector) FROM old_job_vectors LIMIT 1").fetchone()
    assert tuple(row) == (64, 64 * 4)
    [entry] = _ledger(shop.db, "old_jobs_embedded")
    assert json.loads(entry["detail"]) == {"embedded": 4, "model": "fake-hash"}


def test_hybrid_finds_semantic_matches_lexical_misses(shop: Shop) -> None:
    index_racket(shop.db, shop.racket, embedder=FakeEmbedder())
    lexical_only = search_old_jobs(shop.db, "demo", "landing zone staging copy")
    hybrid = search_old_jobs(shop.db, "demo", "landing zone staging copy", embedder=FakeEmbedder())
    assert hybrid[0].sha == shop.shas["sales"]
    assert lexical_only[0].sha == shop.shas["sales"]
    assert 0.0 < hybrid[0].score <= 1.0
    # A vector of a different model is never compared.
    other = FakeEmbedder(model="other")
    assert search_old_jobs(shop.db, "demo", "zzqqy", embedder=other) == []


def test_hybrid_combines_both_scores(shop: Shop) -> None:
    index_racket(shop.db, shop.racket, embedder=FakeEmbedder())
    [top] = search_old_jobs(
        shop.db, "demo", "feat: add sales pipeline", k=1, embedder=FakeEmbedder()
    )
    assert top.sha == shop.shas["sales"]
    assert 0.6 < top.score <= 1.0  # full lexical weight plus most of the semantic part


def test_embedder_down_falls_back_to_lexical(shop: Shop) -> None:
    index_racket(shop.db, shop.racket, embedder=FakeEmbedder())

    class Down(FakeEmbedder):
        def embed(self, texts: list[str]) -> list[list[float]]:
            raise EmbedError("ollama is down")

    results = search_old_jobs(shop.db, "demo", "sales pipeline", embedder=Down())
    assert results[0].sha == shop.shas["sales"] and results[0].score == 1.0


def test_embed_failure_keeps_the_lexical_index(shop: Shop) -> None:
    class Down(FakeEmbedder):
        def embed(self, texts: list[str]) -> list[list[float]]:
            raise EmbedError("ollama is down")

    with pytest.raises(EmbedError):
        index_racket(shop.db, shop.racket, embedder=Down())
    assert len(shop.indexed()) == 4
    assert shop.db.execute("SELECT COUNT(*) FROM old_job_vectors").fetchone()[0] == 0


# --- isolation -----------------------------------------------------------------------------


def test_one_rackets_commits_never_appear_in_anothers_results(
    db: sqlite3.Connection, make_repo: MakeRepo, tmp_path: Path
) -> None:
    a = make_shop(db, make_repo, tmp_path, "racket-a")
    b = make_shop(db, make_repo, tmp_path, "racket-b")
    a.commit("a1", "feat: billing export", {"billing/export.py": "a"})
    a.commit("a2", "fix: billing rounding", {"billing/round.py": "a"})
    b.commit("b1", "feat: sales pipeline secret sauce", {"adf/pipeline/sales.json": "b"})
    b.commit("b2", "feat: billing pipeline for sales", {"adf/pipeline/billing.json": "b"})
    embedder = FakeEmbedder()
    index_racket(db, a.racket, embedder=embedder)
    index_racket(db, b.racket, embedder=embedder)

    for query in ("sales pipeline secret sauce", "billing pipeline for sales", "billing"):
        for emb in (None, embedder):
            got = {r.sha for r in search_old_jobs(db, "racket-a", query, k=20, embedder=emb)}
            assert got <= set(a.shas.values()), query
            got_b = {r.sha for r in search_old_jobs(db, "racket-b", query, k=20, embedder=emb)}
            assert got_b <= set(b.shas.values()), query
    assert search_old_jobs(db, "racket-a", "sales pipeline secret sauce") == []


def test_scores_use_only_the_rackets_own_statistics(
    db: sqlite3.Connection, make_repo: MakeRepo, tmp_path: Path
) -> None:
    a = make_shop(db, make_repo, tmp_path, "racket-a")
    a.commit("a1", "feat: billing export", {"billing/export.py": "a"})
    a.commit("a2", "feat: invoice list", {"invoice/list.py": "a"})
    index_racket(db, a.racket)
    before = lexical.search(db, "racket-a", "billing export")

    b = make_shop(db, make_repo, tmp_path, "racket-b")
    for i in range(5):
        b.commit(f"b{i}", f"feat: billing export {i}", {f"billing/export{i}.py": "b"})
    index_racket(db, b.racket)
    store.bind_racket(db, a.racket)  # D-037: each racket has its own index
    assert lexical.search(db, "racket-a", "billing export") == before


# --- contract snippet ----------------------------------------------------------------------


def test_format_for_contract() -> None:
    results = [
        OldJob("a" * 40, "feat: add sales pipeline", ("adf/pipeline/sales.json",), 1.0, "Copy."),
        OldJob("b" * 40, "feat: many files", tuple(f"f{i}.sql" for i in range(12)), 0.5, ""),
    ]
    text = format_for_contract(results)
    assert CONTRACT_INTRO in text
    assert CONTRACT_INTRO.startswith("These past changes are the closest examples.")
    assert "`aaaaaaaaaa` feat: add sales pipeline" in text
    assert "files: `adf/pipeline/sales.json`" in text
    assert "(+2 more)" in text and "`f9.sql`" in text and "`f10.sql`" not in text
    assert format_for_contract([]) == ""
