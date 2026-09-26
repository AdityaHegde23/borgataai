"""CLI: run one Consigliere tick by hand (the engine normally does this).

The Consigliere (and LangGraph/LangChain) is imported only when the command runs, so the
engine process started from the same CLI never loads LLM libraries.
"""

from __future__ import annotations

from typing import Annotated

import typer

from borgata import cli as _cli
from borgata.cli import _db, _fail, app
from borgata.db import hits as hits_repo
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.plugins.registry import get_registry

consigliere_app = typer.Typer(help="The Consigliere (one per racket).", no_args_is_help=True)
app.add_typer(consigliere_app, name="consigliere")


@consigliere_app.command("tick")
def tick_cmd(
    racket_id: str,
    fallback: Annotated[bool, typer.Option(help="Use the deterministic policy, no model.")] = False,
) -> None:
    """Run one tick now: fresh, or resuming a Capo result or Don's answer."""
    from borgata.consigliere.runner import run_tick

    settings = _cli._settings()
    with _db(settings) as conn:
        racket = rackets_repo.get(conn, racket_id)
        if racket is None or not racket.blessed:
            raise _fail(f"no blessed racket {racket_id!r}")
        model = (
            settings.crews.claude.api_model
            if racket.consigliere_crew == "claude"
            else settings.crews.local.model
        )
        with transaction(conn):
            hit_id = hits_repo.create(
                conn,
                role="consigliere",
                model=model,
                racket_id=racket_id,
                job_id=None,
                crew=racket.consigliere_crew,
            )
            hits_repo.claim_start(conn, hit_id)
        outcome = run_tick(conn, settings, get_registry(), hit_id, fallback=fallback)
    typer.echo(f"{outcome.status}: {outcome.detail}")
