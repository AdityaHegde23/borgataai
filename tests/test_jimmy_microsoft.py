"""Jimmy's Microsoft account: Keychain, consent, read, and a guarded send."""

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
from borgata.audience import google, microsoft
from borgata.audience.turn.tools import (
    CalendarAdd,
    ChatSend,
    MailSearch,
    MailSend,
    calendar_add,
    chat_send,
    mail_search,
    mail_send,
)
from borgata.cli import app
from borgata.underboss.agent.context import UnderbossContext
from tests.conftest import Family
from tests.fakes import wire_registry
from tests.vetting_fixtures import FAKE_KEY

CLIENT = "11111111-1111-1111-1111-111111111111"
SECRET = "test-secret-value"
CHAT = "19:meeting_abc@thread.v2"


@pytest.fixture(autouse=True)
def _clear_token() -> None:
    microsoft.reset_cache()


def _ctx(family: Family) -> UnderbossContext:
    return UnderbossContext(
        family.db, family.settings, wire_registry(), "h-microsoft", Budget(5, 1000, 60)
    )


def _keys(monkeypatch: pytest.MonkeyPatch, store: dict[str, str]) -> None:
    monkeypatch.setattr(microsoft.keys, "get", lambda account: store.get(account))

    def put(account: str, value: str) -> None:
        store[account] = value

    def delete(account: str) -> None:
        store.pop(account, None)

    monkeypatch.setattr(microsoft.keys, "put", put)
    monkeypatch.setattr(microsoft.keys, "delete", delete)


def _signed_in() -> dict[str, str]:
    return {
        microsoft.CLIENT_ID: CLIENT,
        microsoft.TENANT: "common",
        microsoft.REFRESH: "refresh-1",
    }


def _ask(family: Family) -> None:
    family.db.execute(
        "INSERT INTO questions (id, question, channel, created_at) VALUES (?, ?, ?, ?)",
        ("q-outlook", "any outlook mail", "audience", "2026-10-29T15:00:00Z"),
    )


def test_only_microsoft_hosts_are_called(monkeypatch: pytest.MonkeyPatch) -> None:
    def curl(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("curl")

    monkeypatch.setattr(subprocess, "run", curl)
    with pytest.raises(microsoft.MicrosoftError, match="not a Microsoft API"):
        microsoft._curl("GET", "https://evil.example/inbox", headers={}, body=None)


def test_the_token_is_not_on_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _keys(monkeypatch, {microsoft.CLIENT_ID: CLIENT, microsoft.TENANT: "common"})
    seen: dict[str, str] = {}

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        cfg = Path(argv[-1]).read_text()
        seen["argv"] = " ".join(argv)
        seen["cfg"] = cfg
        seen["path"] = argv[-1]
        Path(cfg.split('output = "')[1].split('"')[0]).write_text('{"mail":"don@example.com"}')
        return subprocess.CompletedProcess(argv, 0, stdout="200", stderr="")

    monkeypatch.setattr(microsoft.subprocess, "run", run)
    code, text = microsoft._curl(
        "GET",
        "https://graph.microsoft.com/v1.0/me",
        headers={"Authorization": "Bearer ewA.test-token"},
        body=None,
    )
    assert code == 200 and "don@example.com" in text
    assert "ewA.test-token" not in seen["argv"]
    assert "Bearer ewA.test-token" in seen["cfg"]
    assert not Path(seen["path"]).exists()


def test_read_mail_uses_the_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _signed_in()
    _keys(monkeypatch, store)
    calls: list[str] = []

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        calls.append(url)
        if "/oauth2/v2.0/token" in url:
            assert headers.get("Authorization") is None
            assert "grant_type=refresh_token" in (body or "")
            assert "client_secret" not in (body or "")
            return 200, json.dumps({"access_token": "ewA.test-token", "expires_in": 3600})
        assert headers["Authorization"] == "Bearer ewA.test-token"
        assert "/mailFolders/inbox/messages" in url
        return 200, json.dumps(
            {
                "value": [
                    {
                        "subject": "Lunch",
                        "receivedDateTime": "2026-10-28T15:00:00Z",
                        "bodyPreview": "See you at 3",
                        "from": {"emailAddress": {"name": "Ada", "address": "ada@example.com"}},
                    }
                ]
            }
        )

    monkeypatch.setattr(microsoft, "_transport", transport)
    lines = microsoft.mail_lines(microsoft.read_mail("in:inbox", limit=5))
    assert lines == ["2026-10-28T15:00:00Z | Ada <ada@example.com> | Lunch | See you at 3"]
    assert "/oauth2/v2.0/token" in calls[0]


def test_read_chat_keeps_the_chat_id(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _signed_in()
    _keys(monkeypatch, store)

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        if "/oauth2/v2.0/token" in url:
            return 200, json.dumps({"access_token": "ewA.test-token", "expires_in": 3600})
        assert "/me/chats" in url
        return 200, json.dumps(
            {
                "value": [
                    {
                        "id": CHAT,
                        "topic": "MerchX",
                        "chatType": "group",
                        "lastMessagePreview": {
                            "createdDateTime": "2026-10-28T15:00:00Z",
                            "body": {"content": "see you there"},
                            "from": {"user": {"displayName": "Ada"}},
                        },
                    }
                ]
            }
        )

    monkeypatch.setattr(microsoft, "_transport", transport)
    lines = microsoft.chat_lines(microsoft.read_chat(limit=5))
    assert lines == [f"2026-10-28T15:00:00Z | MerchX [{CHAT}] | Ada | see you there"]


def test_connect_stores_the_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {microsoft.CLIENT_ID: CLIENT, microsoft.TENANT: "common"}
    _keys(monkeypatch, store)

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        if "/oauth2/v2.0/token" in url:
            assert "code_verifier" in (body or "")
            assert "client_secret" not in (body or "")
            assert "Authorization" not in headers
            return 200, json.dumps(
                {"access_token": "ewA.test-token", "refresh_token": "refresh-1", "expires_in": 3600}
            )
        if url.startswith("https://graph.microsoft.com/v1.0/me"):
            assert headers["Authorization"] == "Bearer ewA.test-token"
            return 200, json.dumps({"mail": "don@example.com"})
        raise AssertionError(url)

    monkeypatch.setattr(microsoft, "_transport", transport)

    def opener(url: str) -> None:
        assert SECRET not in url
        assert "Chat.ReadWrite" in url and "Mail.Send" in url and "code_challenge=" in url
        query = parse_qs(urlparse(url).query)
        target = (
            query["redirect_uri"][0]
            + "?"
            + urlencode({"code": "4/abc", "state": query["state"][0]})
        )
        with urlopen(target, timeout=5) as resp:
            assert b"connected" in resp.read()

    assert microsoft.connect(opener=opener, timeout_s=5) == "don@example.com"
    assert store[microsoft.REFRESH] == "refresh-1"
    assert "ewA.test-token" not in store.values()


def test_a_mismatched_state_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {microsoft.CLIENT_ID: CLIENT, microsoft.TENANT: "common"}
    _keys(monkeypatch, store)

    def opener(url: str) -> None:
        query = parse_qs(urlparse(url).query)
        target = query["redirect_uri"][0] + "?" + urlencode({"code": "4/abc", "state": "nope"})
        try:
            with urlopen(target, timeout=5) as resp:
                resp.read()
        except HTTPError:
            return

    with pytest.raises(microsoft.MicrosoftError, match="unexpected"):
        microsoft.connect(opener=opener, timeout_s=5)
    assert microsoft.REFRESH not in store


def test_setup_does_not_print_the_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stored: dict[str, str] = {}
    _keys(monkeypatch, stored)
    path = tmp_path / "client.json"
    path.write_text(json.dumps({"clientId": CLIENT, "clientSecret": SECRET, "tenant": "common"}))
    result = CliRunner().invoke(app, ["jimmy", "microsoft", "setup", str(path)])
    assert result.exit_code == 0
    assert SECRET not in result.stdout
    assert stored[microsoft.CLIENT_SECRET] == SECRET


def test_setup_stores_a_public_client_id(monkeypatch: pytest.MonkeyPatch) -> None:
    stored: dict[str, str] = {microsoft.CLIENT_SECRET: "old-secret-value"}
    _keys(monkeypatch, stored)
    result = CliRunner().invoke(app, ["jimmy", "microsoft", "setup", CLIENT])
    assert result.exit_code == 0
    assert result.stdout.strip() == "client stored"
    assert stored[microsoft.CLIENT_ID] == CLIENT
    assert microsoft.CLIENT_SECRET not in stored


def test_a_google_client_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stored: dict[str, str] = {}
    _keys(monkeypatch, stored)
    path = tmp_path / "client.json"
    path.write_text(json.dumps({"installed": {"client_id": "x.apps.googleusercontent.com"}}))
    result = CliRunner().invoke(app, ["jimmy", "microsoft", "setup", str(path)])
    assert result.exit_code != 0
    assert microsoft.CLIENT_ID not in stored


def test_send_mail_rejects_a_broken_header() -> None:
    with pytest.raises(microsoft.MicrosoftError, match="one line"):
        microsoft.send_mail("ada@example.com\nBcc: x@y.com", "Hi", "body")


def test_add_event_posts_a_reminder(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _signed_in()
    _keys(monkeypatch, store)
    seen: dict[str, object] = {}

    def transport(
        method: str, url: str, headers: dict[str, str], body: str | None
    ) -> tuple[int, str]:
        if "/oauth2/v2.0/token" in url:
            return 200, json.dumps({"access_token": "ewA.test-token", "expires_in": 3600})
        seen["method"] = method
        seen["url"] = url
        seen["body"] = json.loads(body or "{}")
        return 201, json.dumps({"id": "evt-1"})

    monkeypatch.setattr(microsoft, "_transport", transport)
    assert microsoft.add_event("Dentist", "2026-10-30T15:00:00-07:00") == "evt-1"
    body = seen["body"]
    assert seen["method"] == "POST"
    assert str(seen["url"]).endswith("/me/events")
    assert isinstance(body, dict)
    assert body["subject"] == "Dentist"
    assert body["isReminderOn"] is True
    assert body["start"]["timeZone"] == "UTC"
    assert body["start"]["dateTime"] == "2026-10-30T22:00:00"


def test_mail_search_labels_both_accounts(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(microsoft, "connected", lambda: True)
    monkeypatch.setattr(
        google,
        "read_mail",
        lambda *a, **k: [google.Mail("Ada", "Lunch", "Wed", "See you at 3")],
    )
    monkeypatch.setattr(
        microsoft,
        "read_mail",
        lambda *a, **k: [microsoft.Mail("Bea <b@x.com>", "Standup", "Thu", "room 2")],
    )
    text = mail_search(_ctx(family), MailSearch())
    assert "gmail: Wed | Ada | Lunch | See you at 3" in text
    assert "outlook: Thu | Bea <b@x.com> | Standup | room 2" in text
    actions = {row[0] for row in family.db.execute("SELECT action FROM ledger").fetchall()}
    assert {"jimmy_google_read", "jimmy_microsoft_read"} <= actions


def test_a_pasted_password_from_outlook_is_withheld(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ask(family)
    monkeypatch.setattr(microsoft, "connected", lambda: True)
    monkeypatch.setattr(google, "read_mail", lambda *a, **k: [])
    monkeypatch.setattr(
        microsoft,
        "read_mail",
        lambda *a, **k: [microsoft.Mail("x", "keys", "Wed", "Password=super-secret-value")],
    )
    text = mail_search(_ctx(family), MailSearch())
    assert "super-secret-value" not in text
    assert "withheld" in text
    row = family.db.execute(
        "SELECT detail FROM ledger WHERE action = 'jimmy_microsoft_read'"
    ).fetchone()
    assert row is not None
    assert "keys" not in row[0]


def _no_gmail(*_a: object, **_k: object) -> str:
    raise AssertionError("gmail")


def test_outlook_send_does_not_touch_gmail(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(google, "send_mail", _no_gmail)
    monkeypatch.setattr(microsoft, "send_mail", lambda *a, **k: "sent")
    text = mail_send(
        _ctx(family),
        MailSend(to="ada@example.com", subject="Hi", body="hello", host="outlook"),
    )
    assert text == "sent"
    row = family.db.execute(
        "SELECT detail FROM ledger WHERE action = 'jimmy_microsoft_write'"
    ).fetchone()
    assert row is not None
    assert "hello" not in row[0] and '"count": 1' in row[0]


def test_a_secret_is_not_sent_to_outlook(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)

    def sent(*_a: object, **_k: object) -> str:
        raise AssertionError("sent")

    monkeypatch.setattr(microsoft, "send_mail", sent)
    with pytest.raises(Refusal):
        mail_send(
            _ctx(family),
            MailSend(to="ada@example.com", subject="hi", body=f"key {FAKE_KEY}", host="outlook"),
        )


def test_a_teams_chat_id_posts_to_teams(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(google, "send_chat", _no_gmail)
    monkeypatch.setattr(microsoft, "send_chat", lambda *a, **k: "m1")
    text = chat_send(_ctx(family), ChatSend(space=CHAT, text="hello"))
    assert text == "sent m1"


def test_an_outlook_reminder_uses_graph(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(google, "add_event", _no_gmail)
    monkeypatch.setattr(microsoft, "add_event", lambda *a, **k: "evt-9")
    text = calendar_add(
        _ctx(family),
        CalendarAdd(summary="Dentist", start="2026-10-30T15:00:00-07:00", host="outlook"),
    )
    assert text == "created evt-9"
