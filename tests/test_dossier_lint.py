from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from borgata.dossier.lint import find_problems, latest_findings, lint
from borgata.dossier.write import update_index
from tests.dossier_helpers import NS, hand_page, ledger_actions, make_dossier


def _kinds(dossier: Path) -> set[tuple[str, str]]:
    return {(f.kind, f.page) for f in find_problems(dossier)}


def test_a_healthy_wiki_has_no_findings(tmp_path: Path) -> None:
    dossier = make_dossier(tmp_path / "dossiers")
    wiki = dossier / "wiki"
    hand_page(wiki, "context", "# Context\n[[modules/a]]\n")
    hand_page(wiki, "modules/a", "# A\n[[context]]\n")
    update_index(wiki, "context", "What the racket is for")
    assert find_problems(dossier) == []


def test_each_finding_kind(tmp_path: Path) -> None:
    dossier = make_dossier(tmp_path / "dossiers")
    wiki = dossier / "wiki"
    (dossier / "raw" / "spec.md").write_text("spec\n")
    hand_page(wiki, "context", "# C\n[[gone]] [[../x]] [[stale]] [[big]] [[nofront]]\n")
    hand_page(wiki, "lonely", "# Nobody links here\n")
    (wiki / "nofront.md").write_text("# No frontmatter\n")
    hand_page(wiki, "big", "x" * 7000)
    hand_page(wiki, "stale", "# S\n", sources=["raw/spec.md", "raw/missing.pdf"])
    future = parse_ts("2026-09-01T00:00:00Z") + 3600
    os.utime(dossier / "raw" / "spec.md", (future, future))
    update_index(wiki, "context", "Context")
    update_index(wiki, "deleted-page", "Was here once")

    kinds = _kinds(dossier)
    assert ("broken_link", "context") in kinds
    assert ("orphan", "lonely") in kinds
    assert ("frontmatter", "nofront") in kinds
    assert ("oversized", "big") in kinds
    assert ("stale", "stale") in kinds
    assert ("missing_source", "stale") in kinds
    assert ("index_missing_page", "deleted-page") in kinds
    assert ("orphan", "context") not in kinds  # listed in index.md
    broken = [f.message for f in find_problems(dossier) if f.kind == "broken_link"]
    assert any("[[gone]]: no such page" in m for m in broken)
    assert any("not a page name" in m for m in broken)


def test_page_updated_after_its_source_is_not_stale(tmp_path: Path) -> None:
    dossier = make_dossier(tmp_path / "dossiers")
    (dossier / "raw" / "spec.md").write_text("spec\n")
    past = parse_ts("2026-01-01T00:00:00Z")
    os.utime(dossier / "raw" / "spec.md", (past, past))
    hand_page(dossier / "wiki", "p", "# P\n", sources=["raw/spec.md"])
    assert not any(f.kind == "stale" for f in find_problems(dossier))


def test_lint_stores_findings_for_the_books(db: sqlite3.Connection, tmp_path: Path) -> None:
    dossier = make_dossier(tmp_path / "dossiers")
    hand_page(dossier / "wiki", "lonely", "# L\n[[gone]]\n")
    findings = lint(db, NS, dossier, actor="consigliere:demo")
    assert {f.kind for f in findings} == {"orphan", "broken_link"}
    row = db.execute("SELECT value FROM family WHERE key = 'dossier_lint:demo'").fetchone()
    stored = json.loads(row["value"])
    assert stored["counts"] == {"broken_link": 1, "orphan": 1}
    assert stored["findings"][0] == {
        "kind": "broken_link",
        "page": "lonely",
        "message": "[[gone]]: no such page",
    }
    assert latest_findings(db, NS) == stored
    assert ledger_actions(db)[-1] == "dossier_lint"
    assert (dossier / "wiki" / "log.md").read_text().splitlines()[-1].endswith("lint (2 findings)")
    lint(db, NS, dossier)  # re-run overwrites, doesn't duplicate
    assert (
        db.execute("SELECT count(*) FROM family WHERE key LIKE 'dossier_lint:%'").fetchone()[0] == 1
    )


def test_underboss_lint_key(db: sqlite3.Connection, tmp_path: Path) -> None:
    dossier = make_dossier(tmp_path / "dossiers", "underboss")
    lint(db, "underboss", dossier)
    assert latest_findings(db, "underboss") is not None
    assert db.execute("SELECT 1 FROM family WHERE key = 'dossier_lint:underboss'").fetchone()


def parse_ts(iso: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
