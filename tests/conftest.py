from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from borgata.config import EngineSettings, OldJobsSettings, Settings
from borgata.db.connection import connect
from borgata.db.migrate import migrate
from borgata.models import Job

if TYPE_CHECKING:
    from borgata.recruiter import Draft

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO_ROOT / "migrations"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell (BORGATA_*) out of the tests."""
    for key in list(os.environ):
        if key.startswith("BORGATA_"):
            monkeypatch.delenv(key)
    # Git may only use local transports in tests: a stray fetch of an https remote fails fast.
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")


@pytest.fixture(autouse=True)
def _fresh_wire_memory() -> None:
    """The Wire sender and the Lookout keep an in-process dedupe memory (for an unwritable
    DB). It's module state, so clear it or one test's alert suppresses another's."""
    from borgata import lookout
    from borgata.wire import sender

    sender._memory.clear()
    lookout._memory.clear()


@pytest.fixture(autouse=True)
def _no_real_agent_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Engine tests must never start a real Consigliere or Underboss (they'd call a model).
    Tests that want ticks inject their own spawners."""
    from borgata.underboss.engine import loop

    def refuse(settings: object, hit_id: str) -> int:
        return 0

    monkeypatch.setattr(loop, "spawn_consigliere", refuse)
    monkeypatch.setattr(loop, "spawn_underboss", refuse)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(tmp_path / "data" / "borgata.db")
    migrate(conn, MIGRATIONS)
    yield conn
    conn.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path, migrations_dir=MIGRATIONS)


MINIMAL: dict[str, object] = {
    "id": "demo",
    "name": "Demo",
    "trade": "generic",
    "front": "github",
    "git": {"base_branch": "main"},
}

MakeRepo = Callable[..., Path]


@pytest.fixture
def make_repo(tmp_path: Path) -> MakeRepo:
    """Create a throwaway git repo `<tmp>/repos/<name>`, optionally with a remote/manifest."""

    def _make(
        name: str = "demo",
        *,
        remote: str | None = "https://github.com/someone/demo.git",
        manifest: dict[str, object] | None = None,
        raw_manifest: str | None = None,
    ) -> Path:
        path = tmp_path / "repos" / name
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
        if remote:
            subprocess.run(["git", "-C", str(path), "remote", "add", "origin", remote], check=True)
        if manifest is not None or raw_manifest is not None:
            (path / ".borgata").mkdir()
            text = raw_manifest if raw_manifest is not None else yaml.safe_dump(manifest)
            (path / ".borgata" / "racket.yaml").write_text(text)
        return path

    return _make


# ---------------------------------------------------------------------------- Capo family
# A blessed racket on a throwaway repo, a fake `claude`, and secrets planted in the
# environment that must never reach a hit.

FAKE_CLAUDE = Path(__file__).parent / "fixtures" / "fake_claude.py"


@dataclass
class Family:
    db: sqlite3.Connection
    settings: Settings
    repo: Path
    home: Path
    racket_id: str = "demo"

    def job(self, **kw: Any) -> Job:
        from borgata.db import jobs as jobs_repo

        return jobs_repo.create(self.db, self.racket_id, kw.pop("title", "Add capo output"), **kw)

    def mode(self, mode: str) -> None:
        (self.home / ".fake-claude" / "mode").write_text(mode)

    def rate(self, info: dict[str, Any] | None) -> None:
        path = self.home / ".fake-claude" / "rate"
        if info is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps(info))

    def calls(self) -> list[dict[str, Any]]:
        path = self.home / ".fake-claude" / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def send(self, job: Job, crew: str = "local") -> Any:
        from borgata.capo.dispatcher import send_capo
        from borgata.plugins.registry import get_registry

        return send_capo(self.db, self.settings, get_registry(), job.id, crew)  # type: ignore[arg-type]


@pytest.fixture
def family(
    db: sqlite3.Connection, tmp_path: Path, make_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch
) -> Family:
    from borgata.db import rackets as rackets_repo
    from borgata.plugins.registry import get_registry
    from borgata.recruiter import enlist, survey

    home = tmp_path / "home"
    (home / ".fake-claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-leak")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://leak")
    monkeypatch.setenv("GH_TOKEN", "ghp_leak")
    settings = Settings(
        home=REPO_ROOT,
        data_dir=tmp_path / "data",
        dossiers_root=tmp_path / "dossiers",
        turf_root=tmp_path / "turf",
        migrations_dir=MIGRATIONS,
        claude_bin=str(FAKE_CLAUDE),
        # Engine tests dispatch without a Consigliere and without the Underboss agent.
        engine=EngineSettings(direct_dispatch=True, underboss_agent=False),
        old_jobs=OldJobsSettings(semantic=False),  # no real embedder in tests
    )
    repo = make_repo()
    (repo / "README.md").write_text("demo\n")
    git = ["git", "-C", str(repo), "-c", "user.name=don", "-c", "user.email=don@example.com"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    racket = enlist(db, pushing(survey(repo)), get_registry())
    # A local bare repo stands in for the host, so fresh-base fetches (D-026) stay offline.
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)
    (racket.dossier_path / "wiki" / "context.md").write_text("business context\n")
    rackets_repo.set_blessed(db, "demo", True)
    return Family(db, settings, repo, home)


def pushing(draft: Draft) -> Draft:
    """A racket Don has said is worth pushing: its detected host becomes its front (D-035)."""
    if draft.detected_front:
        draft.fields["front"] = draft.detected_front
    return draft


@pytest.fixture
def dossier_store(db: sqlite3.Connection, tmp_path: Path) -> sqlite3.Connection:
    """Bind a dossier store to `db`, for tests of the low-level dossier functions (D-037)."""
    from borgata.dossier import store

    store.bind(db, tmp_path / "store", "racket:demo")
    return db
