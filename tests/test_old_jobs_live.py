"""Old jobs against the real local Ollama embedder (`uv run pytest -m live`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from borgata.old_jobs.index import index_racket
from borgata.old_jobs.search import search_old_jobs
from borgata.old_jobs.semantic import OllamaEmbedder
from tests.conftest import MakeRepo
from tests.test_old_jobs import make_shop


@pytest.mark.live
def test_ollama_embedder_hybrid_search(
    db: sqlite3.Connection, make_repo: MakeRepo, tmp_path: Path
) -> None:
    shop = make_shop(db, make_repo, tmp_path)
    shop.commit("ingest", "feat: ingest customer orders from sftp", {"etl/orders.py": "x"})
    shop.commit("css", "style: darker buttons", {"web/buttons.css": "x"})
    embedder = OllamaEmbedder()
    [probe] = embedder.embed(["hello"])
    assert len(probe) > 100

    assert index_racket(db, shop.racket, embedder=embedder).embedded == 2
    [top, *_] = search_old_jobs(
        db, "demo", "load purchase data from a file server", embedder=embedder
    )
    assert top.sha == shop.shas["ingest"]
