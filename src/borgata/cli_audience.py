"""`borgata audience run` — Jimmy listens. `borgata jimmy digest` — he remembers the day."""

from __future__ import annotations

from typing import Annotated

import typer

from borgata import cli as _cli
from borgata.cli import _fail, app

audience_app = typer.Typer(help="Jimmy listens, then talks back.", no_args_is_help=True)
app.add_typer(audience_app, name="audience")
jimmy_app = typer.Typer(help="Jimmy, Don's personal assistant.", no_args_is_help=True)
app.add_typer(jimmy_app, name="jimmy")


@audience_app.command("run")
def audience_run(
    once: Annotated[bool, typer.Option("--once", help="One listen, then exit.")] = False,
) -> None:
    """Open the mic. Say Jimmy's name; he answers out loud and on the Books."""
    from borgata.audience.ear.loop import run
    from borgata.audience.ear.speech import SpeechUnavailable

    settings = _cli._settings()
    try:
        run(settings, ticks=1 if once else None)
    except SpeechUnavailable as exc:
        raise _fail(str(exc)) from exc


@jimmy_app.command("digest")
def jimmy_digest(
    fallback: Annotated[
        bool, typer.Option("--fallback", help="No model: write the day page only.")
    ] = False,
) -> None:
    """Read every exchange since the last digest and update what Jimmy knows about Don."""
    from borgata import log
    from borgata.audience.digest import as_json, run_digest
    from borgata.db.connection import connect

    log.configure()
    settings = _cli._settings()
    conn = connect(settings.db_path)
    try:
        typer.echo(as_json(run_digest(conn, settings, fallback=fallback)))
    finally:
        conn.close()
