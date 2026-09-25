"""The `borgata` command line (Phase 0: db migrate, recruit, bless, roll-call)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from borgata import log
from borgata.config import Settings, load_settings
from borgata.db import ledger
from borgata.db import rackets as rackets_repo
from borgata.db.connection import connect
from borgata.db.migrate import MigrationError, current_version, discover, migrate
from borgata.db.tx import transaction
from borgata.plugins.registry import get_registry
from borgata.recruiter import RecruitError, recruit

app = typer.Typer(help="Borgata: local multi-agent orchestration.", no_args_is_help=True)
db_app = typer.Typer(help="Database commands.", no_args_is_help=True)
app.add_typer(db_app, name="db")


@app.callback()
def _main() -> None:
    log.configure()


def _settings() -> Settings:
    return load_settings()


def _fail(message: str) -> typer.Exit:
    typer.secho(message, err=True, fg=typer.colors.RED)
    return typer.Exit(code=1)


@contextmanager
def _db(settings: Settings) -> Iterator[sqlite3.Connection]:
    """A connection to a database that is fully migrated, or a clear error."""
    conn = connect(settings.db_path)
    try:
        latest = len(discover(settings.migrations_dir))
        if current_version(conn) != latest:
            raise _fail("database is not migrated; run `borgata db migrate`")
        yield conn
    finally:
        conn.close()


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply pending migrations to data/borgata.db."""
    settings = _settings()
    conn = connect(settings.db_path)
    try:
        applied = migrate(conn, settings.migrations_dir)
    except MigrationError as exc:
        raise _fail(str(exc)) from exc
    finally:
        conn.close()
    if applied:
        typer.echo(f"applied migrations: {', '.join(f'{v:03d}' for v in applied)}")
    else:
        typer.echo("database is up to date")


@app.command("recruit")
def recruit_cmd(
    root: Annotated[
        Path | None, typer.Option(help="Folder to scan (default: RACKETS_ROOT).")
    ] = None,
) -> None:
    """Register rackets found under RACKETS_ROOT. New rackets are always unblessed."""
    settings = _settings()
    scan_root = root or settings.rackets_root
    if scan_root is None:
        raise _fail("RACKETS_ROOT is not set (env var or rackets_root in config/borgata.toml)")
    with _db(settings) as conn:
        try:
            report = recruit(conn, scan_root, get_registry())
        except RecruitError as exc:
            raise _fail(str(exc)) from exc
    for racket_id in report.registered:
        typer.echo(f"recruited  {racket_id} (unblessed)")
    for racket_id in report.archived:
        typer.echo(f"archived   {racket_id} (manifest missing)")
    for w in report.warnings:
        typer.secho(f"warning    {w.path}: {w.message}", fg=typer.colors.YELLOW)
    typer.echo(
        f"{len(report.registered)} recruited, {len(report.unchanged)} unchanged, "
        f"{len(report.archived)} archived, {len(report.warnings)} warnings"
    )


@app.command("bless")
def bless(racket_id: str) -> None:
    """Enable a racket so agents may work on it."""
    with _db(_settings()) as conn, transaction(conn):
        racket = rackets_repo.get(conn, racket_id)
        if racket is None:
            raise _fail(f"no racket {racket_id!r}")
        if racket.status == "archived":
            raise _fail(f"racket {racket_id!r} is archived")
        if racket.blessed:
            typer.echo(f"{racket_id} is already blessed")
            return
        rackets_repo.set_blessed(conn, racket_id, True)
        ledger.write(conn, "don", "racket_blessed", racket_id=racket_id)
    typer.echo(f"blessed {racket_id}")


@app.command("roll-call")
def roll_call() -> None:
    """List rackets with their open jobs and running hits."""
    with _db(_settings()) as conn:
        rackets = rackets_repo.list_all(conn)
        open_jobs = _counts(
            conn,
            "SELECT racket_id, COUNT(*) FROM jobs "
            "WHERE status NOT IN ('done', 'cancelled') GROUP BY racket_id",
        )
        running = _counts(
            conn,
            "SELECT racket_id, COUNT(*) FROM hits WHERE status = 'running' GROUP BY racket_id",
        )
    if not rackets:
        typer.echo("no rackets; run `borgata recruit`")
        return
    header = ("RACKET", "PRI", "BLESSED", "STATUS", "CREW", "TRADE", "FRONT", "JOBS", "HITS")
    rows = [header] + [
        (
            r.id,
            r.priority,
            "yes" if r.blessed else "no",
            r.status,
            r.crew,
            r.trade,
            r.front,
            str(open_jobs.get(r.id, 0)),
            str(running.get(r.id, 0)),
        )
        for r in rackets
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    for row in rows:
        typer.echo("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())


def _counts(conn: sqlite3.Connection, sql: str) -> dict[str, int]:
    return {row[0]: row[1] for row in conn.execute(sql)}
