"""CLI: `borgata bench run <cases.yaml>` — the replay benchmark (§18). Imported lazily."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from borgata import cli as _cli
from borgata.cli import app

bench_app = typer.Typer(help="The replay benchmark.", no_args_is_help=True)
app.add_typer(bench_app, name="bench")


@bench_app.command("run")
def bench_run(
    cases: Path,
    configs: Annotated[
        str | None, typer.Option(help="Comma list, e.g. plain_local,borgata_local")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Report folder (default bench/reports)")] = None,
) -> None:
    """Replay every case under each configuration and write the comparison report."""
    from borgata.bench.run import run_all

    chosen = [c.strip() for c in configs.split(",")] if configs else None
    scores, path = run_all(cases, _cli._settings(), configs=chosen, out_dir=out)
    for s in scores:
        typer.echo(
            f"{s.case:20} {s.config:16} {s.outcome:8} vetting "
            f"{'pass' if s.vetting_passed else 'fail'}  {s.wall_s:.0f}s"
        )
    typer.echo(f"report: {path}")
