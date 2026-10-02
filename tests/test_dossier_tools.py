"""The bound facade: isolation between namespaces and ledgered writes."""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path

import pytest

from borgata.config import DossierSettings
from borgata.dossier import create_skeleton, dossier_dir
from borgata.dossier.namespace import DossierError
from borgata.dossier.tools import DossierTools
from tests.dossier_helpers import ledger_actions, no_secrets, tools_for

PAGE = "# Billing\n\nThe secret sauce of racket {r} is [[context]].\n"


@pytest.fixture
def pair(db: sqlite3.Connection, tmp_path: Path) -> tuple[DossierTools, DossierTools]:
    root = tmp_path / "dossiers"
    a, b = tools_for(db, root, "alpha"), tools_for(db, root, "bravo")
    for tools, r in ((a, "alpha"), (b, "bravo")):
        tools.update_page("billing", PAGE.format(r=r), ["hit:h1"], kind="module", summary=r)
        tools.update_page("context", f"# {r}\n[[billing]]\n", ["hit:h1"], kind="context", summary=r)
        tools.set_fact("focus", r)
    (root / "bravo" / "raw" / "bravo-plan.md").write_text("bravo's plan\n")
    return a, b


def test_a_facade_for_alpha_cannot_see_bravo(pair: tuple[DossierTools, DossierTools]) -> None:
    a, _ = pair
    assert [h.page for h in a.search("sauce")] == ["billing"]
    assert "alpha" in a.read_page("billing").text and "bravo" not in a.read_page("billing").text
    assert a.search("bravo") == []
    assert "index" not in {h.page for h in a.search("alpha")}  # index.md isn't a search hit
    assert a.neighbors("billing").backlinks == ["context", "index"]
    assert a.read_fact("focus") == "alpha" and a.read_facts() == {"focus": "alpha"}
    assert "bravo-plan.md" not in {f.name for f in a.list_raw()}
    for page in ("../bravo/wiki/billing", "racket:bravo/billing", "/tmp/x"):
        with pytest.raises(DossierError):
            a.read_page(page)
    for file in ("../../bravo/raw/bravo-plan.md", "bravo-plan.md"):
        with pytest.raises(DossierError):
            a.read_raw(file)
    with pytest.raises(DossierError, match="links must stay"):
        a.update_page("x", "[[../bravo/wiki/billing]]", ["hit:h2"], kind="note", summary="s")


def test_no_method_takes_a_namespace_or_path() -> None:
    for name, member in inspect.getmembers(DossierTools, inspect.isfunction):
        if name.startswith("_"):
            continue
        params = set(inspect.signature(member).parameters)
        assert not params & {"namespace", "racket_id", "dossier_dir", "wiki_dir", "path"}, name


def test_construction_checks_the_folder_matches_the_namespace(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    path = dossier_dir(tmp_path, "alpha")
    create_skeleton(path, created_by="test")
    DossierTools(db, "racket:alpha", path, no_secrets, actor="consigliere:alpha")
    # D-037: the folder's index.db records its owner; another racket can't bind it.
    with pytest.raises(DossierError, match="belongs to 'racket:alpha'"):
        DossierTools(db, "racket:bravo", path, no_secrets, actor="consigliere:bravo")
    with pytest.raises(DossierError):
        DossierTools(db, "alpha", path, no_secrets, actor="x")
    underboss = dossier_dir(tmp_path, "underboss")
    create_skeleton(underboss, created_by="test")
    assert DossierTools(db, "underboss", underboss, no_secrets, actor="underboss_agent").namespace


def test_writes_and_refusals_are_ledgered_with_the_actor(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    tools = tools_for(
        db, tmp_path / "dossiers", "alpha", scanner=lambda t: ["x"] if "pw=" in t else []
    )
    tools.update_page("p", "# P\n", ["hit:h1"], kind="note", summary="s")
    with pytest.raises(DossierError):
        tools.update_page("p", "# P\npw=hunter2\n", ["hit:h1"], kind="note", summary="s")
    with pytest.raises(DossierError):
        tools.update_page("../escape", "# P\n", ["hit:h1"], kind="note", summary="s")
    with pytest.raises(DossierError):
        tools.set_fact("k", "pw=hunter2")
    assert ledger_actions(db)[-4:] == [
        "dossier_write",
        "dossier_write_refused",
        "dossier_write_refused",
        "dossier_fact_refused",
    ]
    rows = db.execute("SELECT actor, racket_id, detail FROM ledger ORDER BY id DESC LIMIT 4")
    for row in rows:
        assert (row["actor"], row["racket_id"]) == ("consigliere:alpha", "alpha")
        assert "hunter2" not in (row["detail"] or "")
        assert "escape" not in (row["detail"] or "")


def test_settings_caps_apply(db: sqlite3.Connection, tmp_path: Path) -> None:
    path = dossier_dir(tmp_path, "alpha")
    create_skeleton(path, created_by="test")
    tools = DossierTools(
        db,
        "racket:alpha",
        path,
        no_secrets,
        actor="consigliere:alpha",
        settings=DossierSettings(page_max_chars=300, read_max_chars=50, raw_max_lines=2),
    )
    with pytest.raises(DossierError, match="Split it"):
        tools.update_page("p", "x" * 400, ["hit:h1"], kind="note", summary="s")
    tools.update_page("p", "x" * 100, ["hit:h1"], kind="note", summary="s")
    assert tools.read_page("p").truncated
    (path / "raw" / "t.txt").write_text("1\n2\n3\n")
    assert tools.read_raw("t.txt").text == "1\n2"


def test_sync_rebuild_and_lint_through_the_facade(db: sqlite3.Connection, tmp_path: Path) -> None:
    tools = tools_for(db, tmp_path / "dossiers", "alpha")
    (tmp_path / "dossiers" / "alpha" / "wiki" / "hand.md").write_text("# Hand edit\nmarzipan\n")
    assert tools.search("marzipan") == []
    assert tools.sync() == ["hand", "index", "log"]
    assert [h.page for h in tools.search("marzipan")] == ["hand"]
    assert tools.rebuild() == 3
    assert {f.kind for f in tools.lint()} == {"frontmatter", "orphan"}
