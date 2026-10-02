"""`borgata old-jobs ...` and `borgata associates ...` (docs/PROJECT.md §12, §3.6)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

import typer

from borgata.associates.registry import AssociateError, load_associates
from borgata.config import Settings, load_settings
from borgata.db import rackets as rackets_repo
from borgata.db.connection import connect
from borgata.db.migrate import current_version, discover
from borgata.dossier import store
from borgata.models import Racket
from borgata.old_jobs.index import OldJobsError, index_racket
from borgata.old_jobs.search import format_for_contract, search_old_jobs
from borgata.old_jobs.semantic import EmbedError, OllamaEmbedder

old_jobs_app = typer.Typer(help="Similar past work per racket (old jobs).", no_args_is_help=True)
associates_app = typer.Typer(help="Optional per-racket tools (MCP servers).", no_args_is_help=True)


def register(app: typer.Typer) -> None:
    """Attach the sub-apps to the main `borgata` app."""
    app.add_typer(old_jobs_app, name="old-jobs")
    app.add_typer(associates_app, name="associates")


def _settings() -> Settings:
    return load_settings()


def _fail(message: str) -> typer.Exit:
    typer.secho(message, err=True, fg=typer.colors.RED)
    return typer.Exit(code=1)


@contextmanager
def _racket_db(settings: Settings, racket_id: str) -> Iterator[tuple[sqlite3.Connection, Racket]]:
    conn = connect(settings.db_path)
    try:
        if current_version(conn) != len(discover(settings.migrations_dir)):
            raise _fail("database is not migrated; run `borgata db migrate`")
        racket = rackets_repo.get(conn, racket_id)
        if racket is None:
            raise _fail(f"no racket {racket_id!r}")
        yield conn, racket
    finally:
        conn.close()


def _embedder(settings: Settings) -> OllamaEmbedder:
    return OllamaEmbedder(settings.old_jobs.embed_url, settings.old_jobs.embed_model)


@old_jobs_app.command("index")
def index_cmd(
    racket_id: str,
    semantic: Annotated[
        bool, typer.Option("--semantic", help="Also embed commits with the local Ollama model.")
    ] = False,
    max_commits: Annotated[int | None, typer.Option(min=1, help="Commits per run.")] = None,
) -> None:
    """Index new commits on the racket's base branch."""
    settings = _settings()
    with _racket_db(settings, racket_id) as (conn, racket):
        try:
            report = index_racket(
                conn,
                racket,
                embedder=_embedder(settings) if semantic else None,
                max_commits=max_commits or settings.old_jobs.max_commits,
            )
        except (OldJobsError, EmbedError) as exc:
            raise _fail(str(exc)) from exc
    note = " (rebuilt: sources changed)" if report.rebuilt else ""
    typer.echo(f"indexed {report.added} new commits for {racket_id}{note}")
    if semantic:
        typer.echo(f"embedded {report.embedded} commits")
    typer.echo(f"at {report.last_sha[:10]}")


@old_jobs_app.command("search")
def search_cmd(
    racket_id: str,
    query: str,
    k: Annotated[int, typer.Option("-k", min=1, max=20, help="How many results.")] = 3,
    semantic: Annotated[
        bool, typer.Option("--semantic", help="Hybrid lexical + semantic search.")
    ] = False,
    contract: Annotated[
        bool, typer.Option("--contract", help="Print the contract snippet instead.")
    ] = False,
) -> None:
    """Show the racket's closest past changes for a query."""
    settings = _settings()
    with _racket_db(settings, racket_id) as (conn, racket):
        store.bind_racket(conn, racket)
        results = search_old_jobs(
            conn, racket_id, query, k=k, embedder=_embedder(settings) if semantic else None
        )
    if not results:
        typer.echo("no similar past changes (is the racket indexed?)")
        return
    if contract:
        typer.echo(format_for_contract(results), nl=False)
        return
    for r in results:
        typer.echo(f"{r.score:.3f}  {r.sha[:10]}  {r.subject}")
        for f in r.files[:10]:
            typer.echo(f"               {f}")


@associates_app.command("list")
def associates_list() -> None:
    """List the associates registered in config/associates.toml."""
    settings = _settings()
    try:
        registry = load_associates(settings.associates.registry)
    except AssociateError as exc:
        raise _fail(str(exc)) from exc
    if not registry:
        typer.echo(f"no associates registered in {settings.associates.registry}")
        return
    rows = [("ASSOCIATE", "EGRESS", "COMMAND", "ENV", "NOTES")] + [
        (
            associate_id,
            "yes" if a.egress else "no",
            " ".join([a.command, *a.args]),
            ",".join(a.env) or "-",
            a.notes,
        )
        for associate_id, a in sorted(registry.items())
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        typer.echo("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip())
    if not settings.associates.allow_egress:
        typer.echo("egress is off for the family: egress associates are refused")
