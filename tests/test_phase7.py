"""Phase 7 acceptance: a racket without an associate can't use it; contracts include
relevant past work; old-jobs search stays inside one racket."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from borgata.capo.dispatcher import DispatchError, hit_dir_for
from borgata.consigliere.runner import run_tick
from borgata.db import hits as hits_repo
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.recruiter import enlist, survey
from tests.conftest import Family, MakeRepo
from tests.fakes import Script, call, fake_registry

REG = fake_registry()

ASSOCIATES = """
[associates.dev_db]
command = "uvx"
args = ["mcp-server-sqlite", "--db-path", "/tmp/dev.db"]
notes = "read-only dev database"

[associates.web_search]
command = "npx"
args = ["-y", "some-search-mcp"]
egress = true
"""


@pytest.fixture
def associates(family: Family, tmp_path: Path) -> Path:
    path = tmp_path / "associates.toml"
    path.write_text(ASSOCIATES)
    family.settings.associates.registry = path
    return path


def _set_associates(family: Family, *ids: str) -> None:
    import json

    family.db.execute("UPDATE rackets SET associates = ? WHERE id = 'demo'", (json.dumps(ids),))


def test_a_racket_without_an_associate_cannot_use_it(family: Family, associates: Path) -> None:
    family.send(family.job())
    assert family.calls()[-1]["mcp"] == {"servers": [], "mode": "0o600"}
    _set_associates(family, "dev_db")
    out = family.send(family.job())
    call_ = family.calls()[-1]
    assert call_["mcp"] == {"servers": ["dev_db"], "mode": "0o600"}  # exactly what it enabled
    assert "--strict-mcp-config" in call_["argv"]
    assert not (hit_dir_for(family.settings, out.hit_id) / "mcp.json").exists()  # removed after


def test_unknown_or_disallowed_associates_refuse_the_hit(family: Family, associates: Path) -> None:
    _set_associates(family, "not_registered")
    with pytest.raises(DispatchError, match="associates"):
        family.send(family.job())
    family.settings.associates.allow_egress = False
    _set_associates(family, "web_search")
    with pytest.raises(DispatchError, match="associates"):
        family.send(family.job())


def _commit(repo: Path, path: str, text: str, message: str) -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    git = ["git", "-C", str(repo), "-c", "user.name=don", "-c", "user.email=don@example.com"]
    subprocess.run([*git, "add", path], check=True)
    subprocess.run([*git, "commit", "-q", "-m", message], check=True)


def _tick(family: Family, model: Script, racket_id: str = "demo") -> None:
    with transaction(family.db):
        hit_id = hits_repo.create(
            family.db,
            role="consigliere",
            model="scripted",
            racket_id=racket_id,
            job_id=None,
            crew="local",
        )
        hits_repo.claim_start(family.db, hit_id)
    run_tick(family.db, family.settings, REG, hit_id, model=model)


def test_contracts_include_relevant_past_work(family: Family, make_repo: MakeRepo) -> None:
    _commit(family.repo, "pipelines/load_orders.json", "{}", "feat: load orders pipeline")
    _commit(family.repo, "pipelines/load_customers.json", "{}", "feat: load customers pipeline")
    _commit(family.repo, "README.md", "tea\n", "docs: readme")
    job = family.job(
        title="Add a load invoices pipeline",
        description="New pipeline that loads invoices, like the others",
    )
    _tick(family, Script(call("send_capo", job_id=job.id, contract="Build it.")))
    [hit] = [h for h in hits_repo.with_status(family.db, "queued") if h.role == "capo"]
    brief = (hit_dir_for(family.settings, hit.id) / "brief.md").read_text()
    assert "closest examples" in brief
    assert "load orders pipeline" in brief and "pipelines/load_orders.json" in brief


def test_old_jobs_search_stays_in_its_racket(family: Family, make_repo: MakeRepo) -> None:
    other_repo = make_repo("other")
    _commit(other_repo, "zebra.py", "x = 1\n", "feat: zebra stripes")
    other = enlist(family.db, survey(other_repo), REG, family.settings.dossiers_root)
    rackets_repo.set_blessed(family.db, other.id, True)
    _commit(family.repo, "tea.py", "x = 1\n", "feat: tea kettle")
    _tick(family, Script(call("end_tick", summary="index")), racket_id=other.id)  # indexes other
    model = Script(
        call("search_old_jobs", query="zebra stripes"),
        call("search_old_jobs", query="tea kettle"),
        call("end_tick", summary="s"),
    )
    _tick(family, model)
    results = [str(m.content) for m in model.seen[-1] if m.type == "tool"]
    assert "zebra" not in results[0]
    assert "tea kettle" in results[1]
