"""Each dossier keeps its own index.db, next to its files (D-037)."""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest

from borgata.db.connection import connect
from borgata.dossier import store
from borgata.dossier.namespace import DossierError
from borgata.dossier.tools import DossierTools
from tests.dossier_helpers import no_secrets


def _racket(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def test_racket_state_lives_in_the_racket_and_git_cant_see_it(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    repo = _racket(tmp_path, "shop")
    dossier = store.racket_dir(repo)
    assert dossier == repo / ".borgata" / "dossier"
    store.hide_from_git(dossier)
    tools = DossierTools(db, "racket:shop", dossier, no_secrets, actor="consigliere:shop")
    tools.set_fact("focus", {"job": "j1"})
    assert (repo / ".borgata" / "local" / "index.db").is_file()
    (dossier / "wiki").mkdir(parents=True)
    (dossier / "wiki" / "context.md").write_text("# Context\n")
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "-uall"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert status == ""
    # The family DB holds none of it.
    assert (
        db.execute("SELECT name FROM main.sqlite_master WHERE name = 'dossier'").fetchone() is None
    )


def test_tracked_config_next_to_it_stays_visible(tmp_path: Path) -> None:
    repo = _racket(tmp_path, "client")
    (repo / ".borgata").mkdir()
    (repo / ".borgata" / "rules.md").write_text("no force pushes\n")
    store.hide_from_git(store.racket_dir(repo))
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "-uall"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert status.strip() == "?? .borgata/rules.md"


def test_a_store_belongs_to_one_namespace(db: sqlite3.Connection, tmp_path: Path) -> None:
    dossier = store.racket_dir(_racket(tmp_path, "a"))
    store.bind(db, dossier, "racket:a")
    with pytest.raises(DossierError, match="belongs to 'racket:a'"):
        store.bind(db, dossier, "racket:b")  # same file, already attached
    other = connect(tmp_path / "other.db")
    with pytest.raises(DossierError, match="belongs to 'racket:a'"):
        store.bind(other, dossier, "racket:b")  # fresh connection


def test_one_store_at_a_time_and_never_mid_transaction(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    a = store.racket_dir(_racket(tmp_path, "a"))
    b = store.racket_dir(_racket(tmp_path, "b"))
    store.bind(db, a, "racket:a")
    db.execute("INSERT INTO dossier VALUES ('racket:a', 'k', '1', 't')")
    store.bind(db, b, "racket:b")
    assert db.execute("SELECT COUNT(*) FROM dossier").fetchone()[0] == 0  # a is gone
    db.execute("BEGIN")
    with pytest.raises(DossierError, match="inside a transaction"):
        store.bind(db, a, "racket:a")
    db.execute("ROLLBACK")


def test_underboss_store_sits_in_its_own_folder(db: sqlite3.Connection, tmp_path: Path) -> None:
    folder = tmp_path / "dossiers" / "underboss"
    store.bind(db, folder, "underboss")
    assert (folder / "index.db").is_file()
