"""Old jobs for the Consigliere (§12): racket-bound search, contract snippets, indexing.

Every call is bound to the tick's racket; the index never crosses rackets.
"""

from __future__ import annotations

import structlog

from borgata.consigliere.context import TickContext
from borgata.dossier import store
from borgata.old_jobs.index import OldJobsError, index_racket
from borgata.old_jobs.search import OldJob, format_for_contract, search_old_jobs
from borgata.old_jobs.semantic import Embedder, OllamaEmbedder

log = structlog.get_logger(__name__)


def embedder(ctx: TickContext) -> Embedder | None:
    cfg = ctx.settings.old_jobs
    return OllamaEmbedder(url=cfg.embed_url, model=cfg.embed_model) if cfg.semantic else None


def search(ctx: TickContext, query: str, *, embedder: Embedder | None = None) -> list[OldJob]:
    store.bind_racket(ctx.conn, ctx.racket)
    return search_old_jobs(ctx.conn, ctx.racket.id, query, k=3, embedder=embedder)


def for_contract(ctx: TickContext, title: str, description: str) -> str:
    """The contract section with the closest past changes, or "" (code adds it, so even a
    weak model's contracts carry the examples)."""
    try:
        return format_for_contract(search(ctx, f"{title}\n{description}", embedder=embedder(ctx)))
    except Exception as exc:  # retrieval is a bonus: never block a Capo on it
        log.warning("old_jobs_search_failed", racket=ctx.racket.id, error=str(exc)[:200])
        return ""


def refresh_index(ctx: TickContext) -> None:
    """Incremental: only commits not indexed yet. Falls back to lexical if embedding fails."""
    try:
        index_racket(
            ctx.conn,
            ctx.racket,
            embedder=embedder(ctx),
            max_commits=ctx.settings.old_jobs.max_commits,
            actor=ctx.actor,
        )
    except (OldJobsError, Exception) as exc:
        log.warning("old_jobs_index_failed", racket=ctx.racket.id, error=str(exc)[:200])
