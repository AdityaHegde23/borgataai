"""`borgata audience run` — Jimmy listens. `borgata jimmy digest` — he remembers the day."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from borgata import cli as _cli
from borgata.cli import _fail, app

audience_app = typer.Typer(help="Jimmy listens, then talks back.", no_args_is_help=True)
app.add_typer(audience_app, name="audience")
jimmy_app = typer.Typer(help="Jimmy, Don's personal assistant.", no_args_is_help=True)
app.add_typer(jimmy_app, name="jimmy")
google_app = typer.Typer(help="Gmail, Chat, and Calendar.", no_args_is_help=True)
jimmy_app.add_typer(google_app, name="google")
microsoft_app = typer.Typer(help="Outlook, Teams, and Outlook calendar.", no_args_is_help=True)
jimmy_app.add_typer(microsoft_app, name="microsoft")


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


@google_app.command("status")
def google_status() -> None:
    """Whether the OAuth client and refresh token are in the Keychain."""
    from borgata.audience import google

    typer.echo(google.status_text())


@google_app.command("setup")
def google_setup(
    client_json: Annotated[Path, typer.Argument(help="The downloaded Desktop client JSON.")],
) -> None:
    """Store the OAuth client in the Keychain. The file is not copied into the repo."""
    from borgata.audience import google

    try:
        client_id, client_secret = google.load_client(client_json)
        google.store_client(client_id, client_secret)
    except google.GoogleError as exc:
        raise _fail(str(exc)) from exc
    typer.echo("client stored")


@google_app.command("connect")
def google_connect() -> None:
    """Open a browser so Don can allow Jimmy, then store the refresh token."""
    from borgata.audience import google

    typer.echo("Opening a browser. Allow Jimmy on the Google page.")
    try:
        email = google.connect()
    except google.GoogleError as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"connected as {email}")


def _echo_report(account: str, sections: dict[str, list[str]], errors: dict[str, str]) -> None:
    from borgata.audience import google

    failed = False
    if account:
        shown = google.render([account], google.scan_line)
        typer.echo(f"account: {shown.text}")
    else:
        failed = True
        typer.echo(f"account: failed: {errors.get('account', 'no account')}")
    for name, lines in sections.items():
        if name in errors:
            failed = True
            typer.echo(f"{name}: failed: {errors[name]}")
            continue
        shown = google.render(lines, google.scan_line)
        typer.echo(f"{name}: ok, {shown.count}")
        if shown.text != "(none)":
            for line in shown.text.splitlines():
                typer.echo(f"  {line}")
    if failed:
        raise typer.Exit(code=1)


@google_app.command("read")
def google_read() -> None:
    """Read a little mail, Chat, and calendar, and print whether each one answered."""
    from borgata.audience import google

    try:
        report = google.probe()
    except google.NotConnected as exc:
        raise _fail(str(exc)) from exc
    except google.GoogleError as exc:
        raise _fail(str(exc)) from exc
    _echo_report(
        report.account,
        {"mail": report.mail, "chat": report.chat, "calendar": report.calendar},
        report.errors,
    )


@google_app.command("disconnect")
def google_disconnect() -> None:
    """Remove the refresh token from the Keychain."""
    from borgata.audience import google

    google.disconnect()
    typer.echo("refresh token removed")


@microsoft_app.command("status")
def microsoft_status() -> None:
    """Whether the Entra application and refresh token are in the Keychain."""
    from borgata.audience import microsoft

    typer.echo(microsoft.status_text())


@microsoft_app.command("setup")
def microsoft_setup(
    client: Annotated[
        str, typer.Argument(help="The Entra application (client) ID, or a JSON file.")
    ],
) -> None:
    """Store the application id in the Keychain. A secret is not required."""
    from borgata.audience import microsoft

    try:
        path = Path(client)
        if path.is_file():
            client_id, secret, tenant = microsoft.load_client(path)
        else:
            client_id, secret, tenant = client, "", "common"
        microsoft.store_client(client_id, secret, tenant)
    except microsoft.MicrosoftError as exc:
        raise _fail(str(exc)) from exc
    typer.echo("client stored")


@microsoft_app.command("connect")
def microsoft_connect() -> None:
    """Open a browser so Don can allow Jimmy, then store the refresh token."""
    from borgata.audience import microsoft

    typer.echo("Opening a browser. Accept Jimmy on the Microsoft page.")
    try:
        email = microsoft.connect()
    except microsoft.MicrosoftError as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"connected as {email}")


@microsoft_app.command("read")
def microsoft_read() -> None:
    """Read a little Outlook mail, Teams chat, and calendar. This does not send."""
    from borgata.audience import microsoft

    try:
        report = microsoft.probe()
    except microsoft.NotConnected as exc:
        raise _fail(str(exc)) from exc
    except microsoft.MicrosoftError as exc:
        raise _fail(str(exc)) from exc
    _echo_report(
        report.account,
        {"mail": report.mail, "chat": report.chat, "calendar": report.calendar},
        report.errors,
    )


@microsoft_app.command("disconnect")
def microsoft_disconnect() -> None:
    """Remove the refresh token from the Keychain."""
    from borgata.audience import microsoft

    microsoft.disconnect()
    typer.echo("refresh token removed")
