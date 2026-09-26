"""`borgata wire test` and `borgata lookout run` (docs/PROJECT.md §8.6, §3).

`wire test` really sends: run it yourself to check a channel end to end. Channels are
reached through the registry only (the core never imports a concrete Wire module).
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Annotated, cast

import typer

from borgata import lookout
from borgata.clock import now_iso
from borgata.config import Settings, load_settings
from borgata.db import ledger
from borgata.db.connection import connect
from borgata.db.tx import transaction
from borgata.plugins.protocols import WireChannel
from borgata.plugins.registry import PluginError, get_registry

wire_app = typer.Typer(help="The Wire (P1 notifications).", no_args_is_help=True)
lookout_app = typer.Typer(help="The Lookout (engine watchdog).", no_args_is_help=True)

TEST_MESSAGE = "Borgata: test wire. If you can read this, the Wire works."


def _settings() -> Settings:
    return load_settings()


def register(app: typer.Typer) -> None:
    app.add_typer(wire_app, name="wire")
    app.add_typer(lookout_app, name="lookout")


@wire_app.command("test")
def wire_test(
    channel: Annotated[
        str | None, typer.Option(help="Channel to test (default: each of [wire] channels).")
    ] = None,
) -> None:
    """Send a real test message through a channel (or each configured one)."""
    settings = _settings()
    registry = get_registry()
    names = [channel] if channel else list(settings.wire.channels)
    failed = 0
    conn = connect(settings.db_path)
    try:
        for name in names:
            try:
                plugin = cast(WireChannel, registry.get("wire_channels", name, settings.wire))
                ok = bool(plugin.send(TEST_MESSAGE, urgent=False))
            except PluginError as exc:
                typer.secho(str(exc), err=True, fg=typer.colors.RED)
                ok = False
            _record(conn, name, ok)
            typer.echo(f"{name:10} {'sent' if ok else 'FAILED'}")
            failed += not ok
    finally:
        conn.close()
    if failed:
        raise typer.Exit(code=1)


def _record(conn: sqlite3.Connection, name: str, ok: bool) -> None:
    status = "sent" if ok else "failed"
    wire_id = "w-" + uuid.uuid4().hex[:10]
    try:
        with transaction(conn):
            conn.execute(
                "INSERT INTO wires (id, level, channel, racket_id, dedupe_key, message, status, "
                "created_at) VALUES (?, 'info', ?, NULL, ?, ?, ?, ?)",
                (wire_id, name, f"wire:test:{wire_id}", TEST_MESSAGE, status, now_iso()),
            )
            ledger.write(
                conn, "don", "wire_test", detail={"wire_id": wire_id, "channel": name, "ok": ok}
            )
    except sqlite3.Error as exc:  # e.g. not migrated yet; the send itself is what matters
        typer.secho(f"note: not recorded ({exc})", err=True, fg=typer.colors.YELLOW)


@lookout_app.command("run")
def lookout_run(
    once: Annotated[bool, typer.Option(help="Look once and exit (1 if it raised an alarm).")] = (
        False
    ),
) -> None:
    """Watch the Underboss heartbeat; P1 over the Lookout's own sender if it goes quiet."""
    settings = _settings()
    if once:
        alarmed = lookout.run_once(
            settings.db_path, datetime.now(UTC), settings.lookout, settings.wire
        )
        typer.echo("alarm raised" if alarmed else "all quiet")
        raise typer.Exit(code=1 if alarmed else 0)
    lookout.run(settings.db_path, settings.lookout.interval_s, settings.lookout, settings.wire)
