"""The `borgata` command line (Phase 0: db migrate, enlist, recruit, bless, roll-call)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

import typer

from borgata import cli_old_jobs, log
from borgata.capo.dispatcher import DispatchError, send_capo
from borgata.cli_books import books_app
from borgata.cli_wire import register as register_wire
from borgata.config import Settings, load_settings
from borgata.db import jobs as jobs_repo
from borgata.db import ledger, whispers
from borgata.db import rackets as rackets_repo
from borgata.db.connection import connect
from borgata.db.migrate import MigrationError, current_version, discover, migrate
from borgata.db.tx import transaction
from borgata.plugins.registry import get_registry
from borgata.recruiter import EnlistError, check_rackets, enlist, onboarding_job, survey

app = typer.Typer(help="Borgata: local multi-agent orchestration.", no_args_is_help=True)
db_app = typer.Typer(help="Database commands.", no_args_is_help=True)
app.add_typer(db_app, name="db")
send_app = typer.Typer(help="Send agents to work.", no_args_is_help=True)
app.add_typer(send_app, name="send")
job_app = typer.Typer(help="Job commands.", no_args_is_help=True)
app.add_typer(job_app, name="job")
app.add_typer(books_app, name="books")
register_wire(app)  # borgata wire test, borgata lookout run
cli_old_jobs.register(app)  # old-jobs, associates


@app.callback()
def _main() -> None:
    log.configure()


def _settings() -> Settings:
    return load_settings()


def _fail(message: str) -> typer.Exit:
    typer.secho(message, err=True, fg=typer.colors.RED)
    return typer.Exit(code=1)


@contextmanager
def _db(settings: Settings, *, any_version: bool = False) -> Iterator[sqlite3.Connection]:
    """A connection to a database that is fully migrated, or a clear error. `any_version`:
    skip the check (`borgata stop` must work even with migrations pending)."""
    conn = connect(settings.db_path)
    try:
        latest = len(discover(settings.migrations_dir))
        if not any_version and current_version(conn) != latest:
            raise _fail("database is not migrated; run `borgata db migrate`")
        yield conn
    finally:
        conn.close()


def _migrate_pending(settings: Settings) -> list[int]:
    """Apply pending migrations (plain, ordered SQL files); used by `borgata start`."""
    conn = connect(settings.db_path)
    try:
        return migrate(conn, settings.migrations_dir)
    except MigrationError as exc:
        raise _fail(str(exc)) from exc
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


@app.command("enlist")
def enlist_cmd(
    path: Path,
    racket_id: Annotated[str | None, typer.Option("--id", help="Racket id (slug).")] = None,
    name: Annotated[str | None, typer.Option(help="Display name.")] = None,
    trade: Annotated[str | None, typer.Option(help="Trade plugin.")] = None,
    front: Annotated[str | None, typer.Option(help="Front (git host) plugin.")] = None,
    base_branch: Annotated[str | None, typer.Option(help="Branch PRs target.")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask to confirm.")] = False,
    init_git: Annotated[
        bool, typer.Option("--init-git", help="A plain folder: set up git in it.")
    ] = False,
) -> None:
    """Add a racket by path. It is registered unblessed; bless it when ready."""
    settings = _settings()
    registry = get_registry()
    try:
        draft = survey(path)
    except EnlistError as exc:
        raise _fail(str(exc)) from exc
    f = draft.fields
    for key, value in (("id", racket_id), ("name", name), ("trade", trade), ("front", front)):
        if value is not None:
            f[key] = value
    if base_branch is not None:
        f.setdefault("git", {})["base_branch"] = base_branch
    for note in draft.notes:
        typer.secho(f"note: {note}", fg=typer.colors.YELLOW)
    if "front" not in f:
        if yes:
            raise _fail(f"--front is required (known: {', '.join(registry.names('fronts'))})")
        f["front"] = typer.prompt(f"front ({', '.join(registry.names('fronts'))})")
    typer.echo(f"racket   {f['id']} ({f['name']})\npath     {draft.racket_path}")
    typer.echo(f"trade    {f['trade']}\nfront    {f['front']}")
    typer.echo(f"base     {f.get('git', {}).get('base_branch')}")
    if not yes and not typer.confirm("enlist this racket?", default=True):
        raise typer.Exit(code=1)
    with _db(settings) as conn:
        try:
            racket = enlist(conn, draft, registry, init_git=init_git)
        except EnlistError as exc:
            raise _fail("cannot enlist: " + "; ".join(exc.problems)) from exc
    typer.echo(f"enlisted {racket.id} (unblessed)")
    typer.echo(f"dossier  {racket.dossier_path}  (drop business docs in raw/)")
    typer.echo(f"next     set flags on the Books, then `borgata bless {racket.id}`")


@app.command("recruit")
def recruit_cmd() -> None:
    """Daily check: archive rackets whose folder or git repo is gone."""
    with _db(_settings()) as conn:
        archived = check_rackets(conn)
    for racket_id in archived:
        typer.echo(f"archived {racket_id} (folder or git repo missing)")
    typer.echo(f"{len(archived)} archived")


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
        onboarding_job(conn, racket_id)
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
        typer.echo("no rackets; add one with `borgata enlist <path>`")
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
    _table(rows[0], rows[1:])


def _counts(conn: sqlite3.Connection, sql: str) -> dict[str, int]:
    return {row[0]: row[1] for row in conn.execute(sql)}


@send_app.command("capo")
def send_capo_cmd(
    job_id: str,
    crew: Annotated[
        str, typer.Option(help="Crew to request: local | claude (raised to the floor if needed).")
    ] = "local",
) -> None:
    """Run one Capo hit for a job, now, and wait for it (Phase 1 manual trigger)."""
    if crew not in ("local", "claude"):
        raise _fail("--crew must be local or claude")
    requested: Literal["local", "claude"] = "claude" if crew == "claude" else "local"
    settings = _settings()
    with _db(settings) as conn:
        try:
            out = send_capo(conn, settings, get_registry(), job_id, requested)
        except DispatchError as exc:
            raise _fail(str(exc)) from exc
    if out.crew != requested:
        typer.secho(f"note: crew raised to {out.crew} (crew floor)", fg=typer.colors.YELLOW)
    s = out.structured or {}
    typer.echo(f"hit      {out.hit_id} {out.status} ({out.exit_reason})")
    typer.echo(f"crew     {out.crew}   session {out.session_id or '-'}")
    typer.echo(f"tokens   in {out.input_tokens or 0}  out {out.output_tokens or 0}")
    typer.echo(f"cost     ${out.cost_usd:.2f}")
    typer.echo(f"branch   {out.branch} ({out.commits} commits)")
    if s:
        typer.echo(f"result   {s.get('status')}: {s.get('summary')}")
        for learning in s.get("learnings") or []:
            typer.echo(f"learned  {learning}")
    if out.status != "succeeded":
        raise typer.Exit(code=1)


@job_app.command("add")
def job_add(
    racket_id: str,
    title: str,
    description: Annotated[str | None, typer.Option(help="What needs doing, in detail.")] = None,
    priority: Annotated[int, typer.Option(min=1, max=5, help="1 = highest.")] = 3,
    critical: Annotated[bool, typer.Option(help="Forces the Claude crew.")] = False,
    ticket: Annotated[
        str | None, typer.Option(help="Outside reference, e.g. PROJ-123 or #45.")
    ] = None,
) -> None:
    """Add a job to a racket."""
    with _db(_settings()) as conn, transaction(conn):
        racket = rackets_repo.get(conn, racket_id)
        if racket is None:
            raise _fail(f"no racket {racket_id!r}")
        if racket.status == "archived":
            raise _fail(f"racket {racket_id!r} is archived")
        try:
            job = jobs_repo.create(
                conn,
                racket_id,
                title,
                description=description,
                priority=priority,
                critical=critical,
                ticket=ticket,
            )
        except ValueError as exc:
            raise _fail(str(exc)) from exc
        ledger.write(conn, "don", "job_added", racket_id=racket_id, job_id=job.id)
        whispers.add(conn, "job_added", racket_id=racket_id, job_id=job.id)
    typer.echo(f"added {job.id} to {racket_id}: {title}")


@job_app.command("import")
def job_import(
    racket_id: str,
    label: Annotated[str, typer.Option(help="Import open tasks with this label.")] = "borgata",
) -> None:
    """Import open tasks from the racket's git host (e.g. labelled GitHub issues) as jobs."""
    from borgata.importer import import_tasks

    with _db(_settings()) as conn:
        racket = rackets_repo.get(conn, racket_id)
        if racket is None:
            raise _fail(f"no racket {racket_id!r}")
        try:
            created = import_tasks(conn, racket, get_registry(), label, actor="don")
        except Exception as exc:
            raise _fail(f"import failed: {exc}") from exc
    typer.echo(f"imported {len(created)} tasks into {racket_id}")


@job_app.command("list")
def job_list(
    racket_id: str,
    status: Annotated[str | None, typer.Option(help="Only jobs in this status.")] = None,
) -> None:
    """List a racket's jobs."""
    with _db(_settings()) as conn:
        if rackets_repo.get(conn, racket_id) is None:
            raise _fail(f"no racket {racket_id!r}")
        jobs = jobs_repo.list_for_racket(conn, racket_id, status)  # type: ignore[arg-type]
    if not jobs:
        typer.echo(f"no jobs for {racket_id}")
        return
    _table(
        ("JOB", "PRI", "CRIT", "STATUS", "ATTEMPTS", "TITLE"),
        [
            (
                j.id,
                str(j.priority),
                "yes" if j.critical else "no",
                j.status,
                str(j.attempts),
                j.title,
            )
            for j in jobs
        ],
    )


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    table: list[Sequence[str]] = [header, *rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(header))]
    for row in table:
        typer.echo("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())


# Sub-apps living in their own modules register themselves on import.
from borgata import cli_audience as _cli_audience  # noqa: E402, F401
from borgata import cli_bench as _cli_bench  # noqa: E402, F401
from borgata import cli_consigliere as _cli_consigliere  # noqa: E402, F401
from borgata import cli_underboss as _cli_underboss  # noqa: E402, F401
