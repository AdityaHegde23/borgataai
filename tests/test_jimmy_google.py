"""Jimmy's Google account: Keychain, consent, read, and a guarded send."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

import pytest
from typer.testing import CliRunner

from borgata.agentshell import Budget, Refusal
from borgata.audience import google
from borgata.audience.turn.tools import (
    CalendarAdd,
    MailSearch,
    MailSend,
    audience_tools,
    calendar_add,
    mail_search,
    mail_send,
)
from borgata.cli import app
from borgata.consigliere.tools import BY_NAME as CONSIGLIERE
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.tools import BY_NAME
from tests.conftest import Family
from tests.fakes import wire_registry
from tests.vetting_fixtures import FAKE_KEY

CLIENT = "jimmy-test.apps.googleusercontent.com"
SECRET = "test-secret-value"


@pytest.fixture(autouse=True)
def _clear_token(monkeypatch: pytest.MonkeyPatch) -> None:
    google.reset_cache()
    monkeypatch.setattr("borgata.audience.turn.tools.microsoft.connected", lambda: False)


def _ctx(family: Family) -> UnderbossContext:
    return UnderbossContext(
        family.db, family.settings, wire_registry(), "h-google", Budget(5, 1000, 60)
    )


def _keys(monkeypatch: pytest.MonkeyPatch, store: dict[str, str]) -> None:
    monkeypatch.setattr(google.keys, "get", lambda account: store.get(account))

    def put(account: str, value: str) -> None:
        store[account] = value

    monkeypatch.setattr(google.keys, "put", put)


def _ask(family: Family, channel: str = "audience") -> None:
    family.db.execute(
        "INSERT INTO questions (id, question, channel, created_at) VALUES (?, ?, ?, ?)",
        ("q-mail", "any mail", channel, "2026-10-29T15:00:00Z"),
    )


def test_google_tools_belong_to_the_audience() -> None:
    names = set(audience_tools())
    names_google = (
        "mail_search",
        "mail_send",
        "chat_recent",
        "chat_send",
        "calendar_upcoming",
        "calendar_add",
    )
    for name in names_google:
        assert name in names
        assert name not in BY_NAME
        assert name not in CONSIGLIERE


def test_a_family_tick_cannot_read_mail(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> list[google.Mail]:
        raise AssertionError("left")

    monkeypatch.setattr(google, "read_mail", boom)
    with pytest.raises(Refusal, match="only for a question"):
        mail_search(_ctx(family), MailSearch(query="in:inbox"))


def test_a_secret_query_does_not_leave(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)

    def boom(*_a: object, **_k: object) -> list[google.Mail]:
        raise AssertionError("left")

    monkeypatch.setattr(google, "read_mail", boom)
    with pytest.raises(Refusal):
        mail_search(_ctx(family), MailSearch(query=f"aws_access_key_id = {FAKE_KEY}"))


def test_a_secret_in_the_inbox_is_withheld(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(
        google,
        "read_mail",
        lambda *a, **k: [
            google.Mail("Ada <ada@example.com>", "Lunch", "Wed", "See you at 3"),
            google.Mail("x", "keys", "Wed", f"aws_access_key_id = {FAKE_KEY}"),
        ],
    )
    text = mail_search(_ctx(family), MailSearch())
    assert "See you at 3" in text
    assert FAKE_KEY not in text
    assert "withheld" in text
    row = family.db.execute(
        "SELECT detail FROM ledger WHERE action = 'jimmy_google_read'"
    ).fetchone()
    detail = row[0]
    assert "Lunch" not in detail and "mail" in detail


def test_four_failures_then_stop(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)

    def down(*_a: object, **_k: object) -> list[google.Mail]:
        raise google.GoogleError("down")

    monkeypatch.setattr(google, "read_mail", down)
    ctx = _ctx(family)
    for _ in range(4):
        assert mail_search(ctx, MailSearch()) == "down"
    with pytest.raises(Refusal, match="enough looking"):
        mail_search(ctx, MailSearch())


def test_not_connected_is_a_spoken_reason(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)

    def missing(*_a: object, **_k: object) -> list[google.Mail]:
        raise google.NotConnected("Google isn't connected. Run `borgata jimmy google connect`.")

    monkeypatch.setattr(google, "read_mail", missing)
    text = mail_search(_ctx(family), MailSearch())
    assert "isn't connected" in text


def test_a_secret_is_not_sent(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)

    def sent(*_a: object, **_k: object) -> str:
        raise AssertionError("sent")

    monkeypatch.setattr(google, "send_mail", sent)
    with pytest.raises(Refusal):
        mail_send(
            _ctx(family),
            MailSend(to="ada@example.com", subject="hi", body=f"key {FAKE_KEY}"),
        )


def test_calendar_add_ledgers_the_count_only(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ask(family)
    monkeypatch.setattr(google, "add_event", lambda *a, **k: "evt-1")
    text = calendar_add(
        _ctx(family),
        CalendarAdd(summary="Dentist", start="2026-10-30T15:00:00-07:00"),
    )
    assert text == "created evt-1"
    row = family.db.execute(
        "SELECT detail FROM ledger WHERE action = 'jimmy_google_write'"
    ).fetchone()
    detail = row[0]
    assert "Dentist" not in detail
    assert '"count": 1' in detail


def test_a_pasted_password_is_withheld() -> None:
    shown = google.render(["hello", "Password=super-secret-value"], lambda _line: None)
    assert "hello" in shown.text
    assert "super-secret-value" not in shown.text
    assert shown.count == 1


def test_send_mail_rejects_a_broken_header() -> None:
    with pytest.raises(google.GoogleError, match="one line"):
        google.send_mail("ada@example.com\nBcc: x@y.com", "Hi", "body")


def test_only_google_hosts_are_called(monkeypatch: pytest.MonkeyPatch) -> None:
    def curl(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("curl")

    monkeypatch.setattr(subprocess, "run", curl)
    with pytest.raises(google.GoogleError, match="not a Google API"):
        google._curl("GET", "https://evil.example/inbox", headers={}, body=None)


def test_the_token_is_not_on_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        cfg = Path(argv[-1]).read_text()
        seen["argv"] = " ".join(argv)
        seen["cfg"] = cfg
        seen["path"] = argv[-1]
        Path(cfg.split('output = "')[1].split('"')[0]).write_text('{"email":"don@example.com"}')
        return subprocess.CompletedProcess(argv, 0, stdout="200", stderr="")

    monkeypatch.setattr(google.subprocess, "run", run)
    code, text = google._curl(
        "GET",
        "https://www.googleapis.com/oauth2/v2/userinfo",
        headers={"Authorization": "Bearer ya29.test-token"},
        body=None,
    )
    assert code == 200 and "don@example.com" in text
    assert "ya29.test-token" not in seen["argv"]
    assert "Bearer ya29.test-token" in seen["cfg"]
    assert not Path(seen["path"]).exists()


def test_read_mail_uses_the_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {google.CLIENT_ID: CLIENT, google.CLIENT_SECRET: SECRET, google.REFRESH: "1//refresh"}
    monkeypatch.setattr(google.keys, "get", lambda account: store.get(account))
    calls: list[str] = []

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        calls.append(url)
        if url.startswith(google.TOKEN_URL):
            assert headers.get("Authorization") is None
            assert "grant_type=refresh_token" in (body or "")
            return 200, json.dumps({"access_token": "ya29.test-token", "expires_in": 3600})
        assert headers["Authorization"] == "Bearer ya29.test-token"
        if "/messages?" in url:
            return 200, json.dumps({"messages": [{"id": "abc"}]})
        if "/messages/abc" in url:
            return 200, json.dumps(
                {
                    "snippet": "See you at 3",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "Ada <ada@example.com>"},
                            {"name": "Subject", "value": "Lunch"},
                            {"name": "Date", "value": "Wed, 28 Oct 2026"},
                        ]
                    },
                }
            )
        raise AssertionError(url)

    monkeypatch.setattr(google, "_transport", transport)
    lines = google.mail_lines(google.read_mail("in:inbox", limit=5))
    assert lines == ["Wed, 28 Oct 2026 | Ada <ada@example.com> | Lunch | See you at 3"]
    assert calls[0].startswith(google.TOKEN_URL)


def test_connect_stores_the_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {google.CLIENT_ID: CLIENT, google.CLIENT_SECRET: SECRET}
    _keys(monkeypatch, store)

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        if url.startswith(google.TOKEN_URL):
            assert "code_verifier" in (body or "")
            assert SECRET in (body or "")
            assert "Authorization" not in headers
            return 200, json.dumps(
                {
                    "access_token": "ya29.test-token",
                    "refresh_token": "1//refresh-token",
                    "expires_in": 3600,
                }
            )
        if url.startswith("https://www.googleapis.com/oauth2/v2/userinfo"):
            assert headers["Authorization"] == "Bearer ya29.test-token"
            return 200, json.dumps({"email": "don@example.com"})
        raise AssertionError(url)

    monkeypatch.setattr(google, "_transport", transport)

    def opener(url: str) -> None:
        assert SECRET not in url
        assert "gmail.modify" in url and "code_challenge=" in url
        query = parse_qs(urlparse(url).query)
        target = (
            query["redirect_uri"][0]
            + "?"
            + urlencode({"code": "4/abc", "state": query["state"][0]})
        )
        with urlopen(target, timeout=5) as resp:
            assert b"connected" in resp.read()

    assert google.connect(opener=opener, timeout_s=5) == "don@example.com"
    assert store[google.REFRESH] == "1//refresh-token"
    assert "ya29.test-token" not in store.values()


def test_a_mismatched_state_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {google.CLIENT_ID: CLIENT, google.CLIENT_SECRET: SECRET}
    _keys(monkeypatch, store)

    def opener(url: str) -> None:
        query = parse_qs(urlparse(url).query)
        target = query["redirect_uri"][0] + "?" + urlencode({"code": "4/abc", "state": "nope"})
        try:
            with urlopen(target, timeout=5) as resp:
                resp.read()
        except HTTPError:
            return

    with pytest.raises(google.GoogleError, match="unexpected"):
        google.connect(opener=opener, timeout_s=5)
    assert google.REFRESH not in store


def test_setup_does_not_print_the_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stored: dict[str, str] = {}
    _keys(monkeypatch, stored)
    path = tmp_path / "client.json"
    path.write_text(json.dumps({"installed": {"client_id": CLIENT, "client_secret": SECRET}}))
    result = CliRunner().invoke(app, ["jimmy", "google", "setup", str(path)])
    assert result.exit_code == 0
    assert SECRET not in result.stdout
    assert stored[google.CLIENT_SECRET] == SECRET


def test_add_event_posts_a_reminder(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {google.CLIENT_ID: CLIENT, google.CLIENT_SECRET: SECRET, google.REFRESH: "1//refresh"}
    _keys(monkeypatch, store)
    seen: dict[str, object] = {}

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        if url.startswith(google.TOKEN_URL):
            return 200, json.dumps({"access_token": "ya29.test-token", "expires_in": 3600})
        seen["method"] = method
        seen["url"] = url
        seen["body"] = json.loads(body or "{}")
        return 200, json.dumps({"id": "evt-1"})

    monkeypatch.setattr(google, "_transport", transport)
    assert google.add_event("Dentist", "2026-10-30T15:00:00-07:00") == "evt-1"
    body = seen["body"]
    assert seen["method"] == "POST"
    assert str(seen["url"]).endswith("/calendars/primary/events")
    assert isinstance(body, dict)
    assert body["summary"] == "Dentist"
    assert body["reminders"]["useDefault"] is True
