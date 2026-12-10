"""CLI for the Underboss engine and family controls: run, lay low, pause, the Bank, launchd.

Settings are looked up through the `cli` module at call time so tests can swap them.
"""

from __future__ import annotations

from typing import Annotated

import typer

from borgata import bank, daemons, launchd
from borgata import cli as _cli
from borgata.cli import _db, _fail, app
from borgata.db.tx import transaction
from borgata.plugins.registry import get_registry
from borgata.underboss.engine import control
from borgata.underboss.engine.loop import Engine

underboss_app = typer.Typer(help="The Underboss engine.", no_args_is_help=True)
bank_app = typer.Typer(help="The Bank: whether Claude-crew work may run.", no_args_is_help=True)
launchd_app = typer.Typer(help="launchd plists for the daemons.", no_args_is_help=True)
app.add_typer(underboss_app, name="underboss")
app.add_typer(bank_app, name="bank")
app.add_typer(launchd_app, name="launchd")


@underboss_app.command("run")
def underboss_run(
    once: Annotated[bool, typer.Option(help="Run a single tick and exit.")] = False,
) -> None:
    """Run the engine loop (launchd keeps it alive)."""
    settings = _cli._settings()
    engine = Engine(settings, get_registry())
    if once:
        with _db(settings) as conn:
            report = engine.tick(conn)
        typer.echo({k: v for k, v in vars(report).items() if v} or "nothing to do")
        return
    with _db(settings):
        pass  # fail fast if not migrated
    engine.run()


@underboss_app.command("tick")
def underboss_tick(
    fallback: Annotated[bool, typer.Option(help="No model: templates only.")] = False,
) -> None:
    """Run one Underboss agent tick now (imported lazily: the engine never loads LLM libs)."""
    from borgata.db import hits as hits_repo
    from borgata.underboss.agent.runner import run_tick

    settings = _cli._settings()
    crew = settings.engine.underboss_crew
    model = settings.crews.claude.api_model if crew == "claude" else settings.crews.local.model
    with _db(settings) as conn:
        with transaction(conn):
            hit_id = hits_repo.create(
                conn, role="underboss", model=model, racket_id=None, job_id=None, crew=crew
            )
            hits_repo.claim_start(conn, hit_id)
        typer.echo(run_tick(conn, settings, get_registry(), hit_id, fallback=fallback))


@app.command("lay-low")
def lay_low_cmd(
    now: Annotated[bool, typer.Option("--now", help="Also kill running hits.")] = False,
    off: Annotated[bool, typer.Option("--off", help="Stop lying low.")] = False,
) -> None:
    """Global pause: no new hits. With --now, running hits are killed (jobs go back to ready)."""
    settings = _cli._settings()
    with _db(settings) as conn:
        killed = control.lay_low(conn, settings, on=not off, now=now and not off, actor="don")
    typer.echo("back to work" if off else f"lying low; killed {len(killed)} hits")


@app.command("pause")
def pause_cmd(racket_id: str) -> None:
    """Stop new work for one racket."""
    with _db(_cli._settings()) as conn:
        if not control.set_paused(conn, racket_id, True, actor="don"):
            raise _fail(f"no active racket {racket_id!r}")
    typer.echo(f"paused {racket_id}")


@app.command("resume")
def resume_cmd(racket_id: str) -> None:
    """Restart new work for one racket."""
    with _db(_cli._settings()) as conn:
        if not control.set_paused(conn, racket_id, False, actor="don"):
            raise _fail(f"no racket {racket_id!r}")
    typer.echo(f"resumed {racket_id}")


@bank_app.command("status")
def bank_status() -> None:
    with _db(_cli._settings()) as conn:
        s = bank.state(conn)
    util = "unknown" if s.seven_day is None else f"{s.seven_day:.0%}"
    typer.echo(f"bank {'open' if s.open else 'closed'}; weekly utilization {util}")
    if not s.open:
        typer.echo(f"reason {s.reason}; reopens {s.reopen_at or 'when Don opens it'}")


@bank_app.command("open")
def bank_open() -> None:
    with _db(_cli._settings()) as conn, transaction(conn):
        bank.open_(conn, by="don", reason="opened by Don")
    typer.echo("bank open")


@bank_app.command("close")
def bank_close() -> None:
    with _db(_cli._settings()) as conn, transaction(conn):
        bank.close(conn, by="don", reason="closed by Don")
    typer.echo("bank closed")


@launchd_app.command("render")
def launchd_render() -> None:
    """Write the plists to <home>/launchd/ (nothing is loaded)."""
    settings = _cli._settings()
    for path in launchd.render(settings, settings.home / "launchd"):
        typer.echo(f"wrote {path}")


@launchd_app.command("install")
def launchd_install() -> None:
    """Copy the plists to ~/Library/LaunchAgents and load them."""
    for path in launchd.install(_cli._settings()):
        typer.echo(f"loaded {path.name}")


@launchd_app.command("uninstall")
def launchd_uninstall() -> None:
    for path in launchd.uninstall():
        typer.echo(f"removed {path.name}")


@app.command("stop")
def stop_cmd() -> None:
    """Pause everything to free the laptop: no new work, running hits stopped (their jobs
    resume on start), engine, Lookout, Audience and Books shut down. Ollama is left alone."""
    settings = _cli._settings()
    with _db(settings, any_version=True) as conn:  # works with migrations pending
        counts = control.stand_down(conn, settings)
        left = control.wait_for_capos(conn)
    stopped = daemons.stop(settings)
    typer.echo(
        f"stopped {counts['capo_hits']} Capo hits and {counts['agent_ticks']} agent "
        f"ticks; daemons down: {', '.join(stopped) or 'none were running'} "
        f"({daemons.mode()})"
    )
    if left:
        typer.echo(f"{left} hits hadn't recorded yet; the engine closes them on start")
    typer.echo("everything resumes with `borgata start`")


@app.command("start")
def start_cmd(
    books: Annotated[bool, typer.Option(help="Also serve the Books.")] = True,
) -> None:
    """Resume after `borgata stop` (or start the family the first time). Pending
    migrations are applied first."""
    settings = _cli._settings()
    applied = _cli._migrate_pending(settings)
    if applied:
        typer.echo(f"applied migrations: {', '.join(f'{v:03d}' for v in applied)}")
    with _db(settings) as conn:
        control.stand_up(conn)
    names = [n for n in daemons.DAEMONS if books or n != "books"]
    started = daemons.start(settings, names)
    typer.echo(
        f"started: {', '.join(started) or 'already running'} ({daemons.mode()}); "
        "interrupted work resumes on the engine's first tick"
    )


@app.command("status")
def status_cmd() -> None:
    """Which daemons are running, and whether the family is stopped or lying low."""
    settings = _cli._settings()
    with _db(settings) as conn:
        from borgata.db import family

        stopped = family.get(conn, "stopped") == "1"
        low = family.lying_low(conn)
    for name, up in daemons.status(settings).items():
        typer.echo(f"{name:10} {'running' if up else 'stopped'}")
    typer.echo(f"family     {'stopped' if stopped else 'lying low' if low else 'working'}")
