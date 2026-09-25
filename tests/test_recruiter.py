from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from borgata.db import rackets as rackets_repo
from borgata.plugins.registry import get_registry
from borgata.recruiter import REPORT_KEY, RecruitError, recruit
from tests.conftest import MakeRacket


def _recruit(db: sqlite3.Connection, tmp_path: Path):  # noqa: ANN202
    return recruit(db, tmp_path / "rackets", get_registry())


def _ledger(db: sqlite3.Connection, action: str) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM ledger WHERE action = ?", (action,)).fetchall()


def test_new_rackets_are_registered_unblessed(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket("alpha", priority="P2", blessed=True)  # manifest can't bless itself
    make_racket("beta")
    report = _recruit(db, tmp_path)
    assert report.registered == ["alpha", "beta"]
    alpha = rackets_repo.get(db, "alpha")
    assert alpha is not None
    assert alpha.blessed is False and alpha.priority == "P2" and alpha.status == "active"
    assert alpha.racket_path == (tmp_path / "rackets" / "alpha").resolve()
    assert alpha.settings["git"] == {"base_branch": "main", "branch_prefix": "agent/"}
    assert any("blessed: true ignored" in w.message for w in report.warnings)
    rows = _ledger(db, "racket_recruited")
    assert {(r["actor"], r["racket_id"]) for r in rows} == {
        ("recruiter", "alpha"),
        ("recruiter", "beta"),
    }


def test_rerun_is_idempotent_and_leaves_db_authoritative(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket("alpha")
    _recruit(db, tmp_path)
    rackets_repo.set_blessed(db, "alpha", True)
    make_racket("alpha", priority="P1")  # manifest edits need `borgata sync`, not recruit
    report = _recruit(db, tmp_path)
    assert report.registered == [] and report.unchanged == ["alpha"]
    alpha = rackets_repo.get(db, "alpha")
    assert alpha is not None and alpha.blessed and alpha.priority == "P3"


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"trade": "cobol"}, "trade: unknown plugin 'cobol'"),
        ({"front": "gitea"}, "front: unknown plugin 'gitea'"),
        ({"git": {}}, "git.base_branch"),
    ],
)
def test_invalid_manifests_are_warned_and_skipped(
    db: sqlite3.Connection,
    tmp_path: Path,
    make_racket: MakeRacket,
    overrides: dict[str, object],
    fragment: str,
) -> None:
    make_racket("bad", **overrides)
    make_racket("good")
    report = _recruit(db, tmp_path)
    assert report.registered == ["good"]
    assert any(fragment in w.message and "bad" in w.path for w in report.warnings)
    assert rackets_repo.get(db, "bad") is None


def test_broken_yaml_is_reported(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket("bad", raw="id: [oops\n")
    report = _recruit(db, tmp_path)
    assert report.registered == []
    assert "invalid YAML" in report.warnings[0].message


def test_symlinked_path_escaping_racket_is_rejected(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    other = make_racket("other")
    sneaky = make_racket("sneaky", paths={"context": "ctx.md"})
    os.symlink(other / ".borgata" / "racket.yaml", sneaky / "ctx.md")
    report = _recruit(db, tmp_path)
    assert report.registered == ["other"]
    assert any("escapes the racket folder" in w.message for w in report.warnings)


def test_duplicate_ids_register_neither(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket("one", id="same")
    make_racket("two", id="same")
    report = _recruit(db, tmp_path)
    assert report.registered == []
    assert sum("duplicate racket id" in w.message for w in report.warnings) == 2


def test_folder_whose_id_changed_is_not_registered_twice(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket("alpha")
    _recruit(db, tmp_path)
    make_racket("alpha", id="renamed")
    report = _recruit(db, tmp_path)
    assert report.registered == []
    assert any("already registered as racket 'alpha'" in w.message for w in report.warnings)


def test_missing_rackets_are_archived_not_deleted(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    path = make_racket("alpha")
    _recruit(db, tmp_path)
    (path / ".borgata" / "racket.yaml").unlink()
    report = _recruit(db, tmp_path)
    assert report.archived == ["alpha"]
    alpha = rackets_repo.get(db, "alpha")
    assert alpha is not None and alpha.status == "archived"
    assert len(_ledger(db, "racket_archived")) == 1
    assert _recruit(db, tmp_path).archived == []  # not archived twice


def test_hidden_folders_and_folders_without_manifest_are_ignored(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket(".hidden")
    (tmp_path / "rackets" / "plain-folder").mkdir()
    report = _recruit(db, tmp_path)
    assert report.registered == [] and report.warnings == []


def test_report_is_kept_in_family_state(
    db: sqlite3.Connection, tmp_path: Path, make_racket: MakeRacket
) -> None:
    make_racket("bad", trade="cobol")
    _recruit(db, tmp_path)
    row = db.execute("SELECT value FROM family WHERE key = ?", (REPORT_KEY,)).fetchone()
    saved = json.loads(row["value"])
    assert saved["registered"] == [] and len(saved["warnings"]) == 1


def test_missing_root_is_an_error(db: sqlite3.Connection, tmp_path: Path) -> None:
    with pytest.raises(RecruitError):
        recruit(db, tmp_path / "nowhere", get_registry())
