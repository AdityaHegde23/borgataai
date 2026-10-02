from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from borgata.db import rackets as rackets_repo
from borgata.plugins.registry import get_registry
from borgata.recruiter import Draft, EnlistError, check_rackets, enlist, survey
from tests.conftest import MINIMAL, MakeRepo


def _enlist(db: sqlite3.Connection, tmp_path: Path, draft: Draft):  # noqa: ANN202
    return enlist(db, draft, get_registry())


def _ledger(db: sqlite3.Connection, action: str) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM ledger WHERE action = ?", (action,)).fetchall()


@pytest.mark.parametrize(
    ("remote", "front"),
    [
        ("https://github.com/me/web-dash.git", "github"),
        ("git@github.com:me/web-dash.git", "github"),
        ("https://org@dev.azure.com/org/proj/_git/repo", "azure_devops"),
        ("https://org.visualstudio.com/proj/_git/repo", "azure_devops"),
        ("https://gitlab.example.com/me/repo.git", None),
        (None, "local"),
    ],
)
def test_survey_drafts_fields_from_the_repo(
    make_repo: MakeRepo, remote: str | None, front: str | None
) -> None:
    draft = survey(make_repo("Web Dash", remote=remote))
    assert draft.fields["id"] == "web-dash"
    assert draft.fields["name"] == "Web Dash"
    assert draft.fields["trade"] == "generic"
    assert draft.fields["git"] == {"base_branch": "main"}
    # D-035: every racket starts local; the origin's host is only detected
    assert draft.fields["front"] == "local"
    assert draft.detected_front == (None if front == "local" else front)
    assert draft.notes
    assert not draft.from_manifest


def test_survey_starts_from_an_optional_manifest(make_repo: MakeRepo) -> None:
    draft = survey(make_repo(manifest={**MINIMAL, "id": "custom", "priority": "P1"}))
    assert draft.from_manifest
    assert draft.fields["id"] == "custom" and draft.fields["priority"] == "P1"


def test_survey_reports_a_broken_manifest(make_repo: MakeRepo) -> None:
    with pytest.raises(EnlistError, match="invalid YAML"):
        survey(make_repo(raw_manifest="id: [oops\n"))


def test_survey_rejects_non_repos_and_subfolders(tmp_path: Path, make_repo: MakeRepo) -> None:
    with pytest.raises(EnlistError, match="not a folder"):
        survey(tmp_path / "nowhere")
    (tmp_path / "plain").mkdir()
    assert survey(tmp_path / "plain").needs_git  # plain folders: git on request (D-030)
    sub = make_repo() / "src"
    sub.mkdir()
    with pytest.raises(EnlistError, match="not the repository root"):
        survey(sub)


def test_enlisted_racket_is_unblessed_with_a_dossier(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo
) -> None:
    repo = make_repo(manifest={**MINIMAL, "blessed": True})  # a manifest can't bless itself
    racket = _enlist(db, tmp_path, survey(repo))
    assert racket.id == "demo" and racket.blessed is False and racket.status == "active"
    assert racket.racket_path == repo.resolve()
    assert racket.dossier_path == repo.resolve() / ".borgata" / "dossier"  # D-037
    for rel in ("raw/README.md", "wiki/index.md", "wiki/log.md"):
        assert (racket.dossier_path / rel).is_file()
    ignore = (repo / ".borgata" / ".gitignore").read_text()
    assert "dossier/" in ignore and "local/" in ignore
    out = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "-uall"], capture_output=True, text=True
    )
    assert "dossier" not in out.stdout and ".gitignore" not in out.stdout  # git can't see it
    [row] = _ledger(db, "racket_enlisted")
    assert (row["actor"], row["racket_id"]) == ("don", "demo")
    assert '"blessed_in_manifest_ignored": true' in row["detail"]


def test_enlist_keeps_existing_dossier_files(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo
) -> None:
    index = tmp_path / "dossiers" / "demo" / "wiki" / "index.md"
    index.parent.mkdir(parents=True)
    index.write_text("mine")
    _enlist(db, tmp_path, survey(make_repo()))
    assert index.read_text() == "mine"


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"trade": "cobol"}, "trade: unknown plugin 'cobol'"),
        ({"front": "gitea"}, "front: unknown plugin 'gitea'"),
        ({"id": "Bad Id"}, "id:"),
        ({"git": {}}, "git.base_branch"),
        ({"id": "underboss"}, "reserved"),
    ],
)
def test_invalid_drafts_are_refused(
    db: sqlite3.Connection,
    tmp_path: Path,
    make_repo: MakeRepo,
    change: dict[str, object],
    fragment: str,
) -> None:
    draft = survey(make_repo())
    draft.fields.update(change)
    with pytest.raises(EnlistError) as exc:
        _enlist(db, tmp_path, draft)
    assert any(fragment in p for p in exc.value.problems)
    assert rackets_repo.list_all(db) == []


def test_symlinked_path_escaping_racket_is_refused(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo
) -> None:
    other = make_repo("other")
    repo = make_repo(manifest={**MINIMAL, "paths": {"context": "ctx.md"}})
    os.symlink(other / ".git" / "config", repo / "ctx.md")
    with pytest.raises(EnlistError, match="escapes the racket folder"):
        _enlist(db, tmp_path, survey(repo))


def test_duplicate_id_and_duplicate_folder_are_refused(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo
) -> None:
    _enlist(db, tmp_path, survey(make_repo("demo")))
    with pytest.raises(EnlistError, match="racket id 'demo' is taken"):
        _enlist(db, tmp_path, survey(make_repo("demo2", manifest=MINIMAL)))
    again = survey(make_repo("demo3"))
    _enlist(db, tmp_path, again)
    again.fields["id"] = "renamed"
    with pytest.raises(EnlistError, match="already racket 'demo3'"):
        _enlist(db, tmp_path, again)


def test_check_archives_vanished_rackets_once(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo
) -> None:
    gone = make_repo("gone")
    _enlist(db, tmp_path, survey(gone))
    _enlist(db, tmp_path, survey(make_repo("kept")))
    shutil.rmtree(gone)
    assert check_rackets(db) == ["gone"]
    assert check_rackets(db) == []
    racket = rackets_repo.get(db, "gone")
    assert racket is not None and racket.status == "archived"
    assert len(_ledger(db, "racket_archived")) == 1


def test_read_only_folder_is_refused_with_a_fix(tmp_path: Path) -> None:
    folder = tmp_path / "unzipped"
    folder.mkdir()
    folder.chmod(0o555)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("running with permissions that ignore the mode bits")
        with pytest.raises(EnlistError) as exc:
            survey(folder)
        assert "read-only" in exc.value.problems[0] and "chmod" in exc.value.problems[0]
    finally:
        folder.chmod(0o755)
