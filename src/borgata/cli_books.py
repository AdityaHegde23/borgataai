"""`borgata books serve`: run the Books on 127.0.0.1 (docs/PROJECT.md §13)."""

from __future__ import annotations

from typing import Annotated

import typer

from borgata.config import load_settings
from borgata.db.connection import connect
from borgata.db.migrate import current_version, discover

HOST = "127.0.0.1"  # local only, by design; remote access later via Tailscale (§13)

books_app = typer.Typer(help="The Books: the family's kanban web app.", no_args_is_help=True)


@books_app.command("serve")
def serve(
    port: Annotated[int | None, typer.Option(help="Port (default from config, 8765).")] = None,
) -> None:
    """Serve the Books on 127.0.0.1 until interrupted."""
    import uvicorn

    from borgata.books.app import create_app

    settings = load_settings()
    conn = connect(settings.db_path)
    try:
        if current_version(conn) != len(discover(settings.migrations_dir)):
            typer.secho("database is not migrated; run `borgata db migrate`", err=True, fg="red")
            raise typer.Exit(code=1)
    finally:
        conn.close()
    port = port or settings.books.port
    typer.echo(f"the Books are open at http://{HOST}:{port}/")
    uvicorn.run(create_app(settings), host=HOST, port=port, log_level="warning")
