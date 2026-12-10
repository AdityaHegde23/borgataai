"""Gmail, Google Chat, and Calendar for Jimmy.

The OAuth client and the refresh token live in the Keychain. An access token
stays in memory for this process. The consent includes write (send mail, post
in Chat, create an event). The ledger records the kind and the count, never
the words.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import unescape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import structlog

from borgata import keys
from borgata.vetting.omerta import OmertaError, scan_text

log = structlog.get_logger(__name__)

CLIENT_ID = "google_client_id"
CLIENT_SECRET = "google_client_secret"
REFRESH = "google_refresh_token"
TOKEN_URL = "https://oauth2.googleapis.com/token"
_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
_CAL = "https://www.googleapis.com/calendar/v3"
_USERINFO = "https://www.googleapis.com/oauth2/v2/userinfo"
_EXPIRED = "the Google connection expired. Run `borgata jimmy google connect` again."
_MISSING = (
    "Google isn't connected. Run `borgata jimmy google setup`, then `borgata jimmy google connect`."
)

# Write is in the grant. A read check uses the same token.
SCOPES = (
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/chat.messages",
)
_PREFIXES = (
    "https://oauth2.googleapis.com/token",
    "https://gmail.googleapis.com/gmail/v1/users/me/",
    "https://www.googleapis.com/oauth2/v2/userinfo",
    "https://www.googleapis.com/calendar/v3/",
    "https://chat.googleapis.com/v1/spaces",
)
_SPACE = re.compile(r"spaces/[A-Za-z0-9_-]+")
_PASTED_SECRET = re.compile(r"(?i)\b(?:password|pwd)\s*=\s*\S+")
_MSG = re.compile(r"^[A-Za-z0-9]+$")
_CAL_ID = re.compile(r"^[A-Za-z0-9_@.\-]+$")
_WHEN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?$")

_TOKEN: tuple[str, float] | None = None


class GoogleError(RuntimeError):
    """Google refused the call, or Jimmy is not connected."""


class NotConnected(GoogleError):
    """No client or no refresh token in the Keychain."""


@dataclass(frozen=True)
class Mail:
    sender: str
    subject: str
    when: str
    snippet: str


@dataclass(frozen=True)
class ChatLine:
    space: str
    sender: str
    text: str
    when: str


@dataclass(frozen=True)
class Event:
    calendar: str
    summary: str
    start: str
    where: str


@dataclass(frozen=True)
class CalendarView:
    calendars: list[str]
    events: list[Event]


@dataclass(frozen=True)
class Report:
    account: str
    mail: list[str]
    chat: list[str]
    calendar: list[str]
    errors: dict[str, str]

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass(frozen=True)
class Shown:
    text: str
    count: int


def reset_cache() -> None:
    global _TOKEN
    _TOKEN = None


def status_text() -> str:
    client = bool(keys.get(CLIENT_ID) and keys.get(CLIENT_SECRET))
    refresh = bool(keys.get(REFRESH))
    return "\n".join(
        [
            f"client: {'stored' if client else 'missing'}",
            f"refresh token: {'stored' if refresh else 'missing'}",
        ]
    )


def disconnect() -> None:
    """Drop the refresh token. The OAuth client stays."""
    keys.delete(REFRESH)
    reset_cache()


def load_client(path: Path) -> tuple[str, str]:
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise GoogleError(f"that client file couldn't be read ({exc})") from exc
    block = raw.get("installed") or raw.get("web") if isinstance(raw, dict) else None
    if not isinstance(block, dict):
        raise GoogleError("that file is not a Google OAuth client")
    client_id = str(block.get("client_id") or "")
    client_secret = str(block.get("client_secret") or "")
    _check_client(client_id, client_secret)
    return client_id, client_secret


def store_client(client_id: str, client_secret: str) -> None:
    _check_client(client_id, client_secret)
    keys.put(CLIENT_ID, client_id)
    keys.put(CLIENT_SECRET, client_secret)
    log.info("google_client_stored")


def connect(*, opener: Callable[[str], None] | None = None, timeout_s: float = 180) -> str:
    """Browser consent. Stores the refresh token and returns the account email."""
    client_id, client_secret = _client()
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    server = _Once(("127.0.0.1", 0), _Handler)
    try:
        bound = server.server_address
        redirect = f"http://{bound[0]}:{int(bound[1])}/"
        server.expected_state = state
        url = _auth_url(client_id=client_id, redirect=redirect, state=state, challenge=challenge)
        threading.Thread(target=lambda: (opener or _open_browser)(url), daemon=True).start()
        code = _wait(server, timeout_s)
    finally:
        server.server_close()
    granted = _form(
        TOKEN_URL,
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect,
        },
    )
    refresh = str(granted.get("refresh_token") or "")
    access = str(granted.get("access_token") or "")
    if not refresh or not access:
        raise GoogleError("Google did not return a refresh token. Connect again and choose Allow.")
    keys.put(REFRESH, refresh)
    _remember(access, int(granted.get("expires_in") or 300))
    log.info("google_connected")
    return read_account()


def read_account() -> str:
    data = _get(_USERINFO)
    email = str(data.get("email") or "").strip()
    if "@" not in email:
        raise GoogleError("Google did not say which account this is")
    return email


def read_mail(query: str = "in:inbox", *, limit: int = 6) -> list[Mail]:
    q = query.strip() or "in:inbox"
    listed = _get(_qs(f"{_GMAIL}/messages", {"q": q, "maxResults": _clamp(limit)}))
    found: list[Mail] = []
    for row in (listed.get("messages") or [])[: _clamp(limit)]:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "")
        if _MSG.fullmatch(mid) is None:
            continue
        message = _get(
            f"{_GMAIL}/messages/{mid}?"
            + urlencode(
                [
                    ("format", "metadata"),
                    ("metadataHeaders", "From"),
                    ("metadataHeaders", "Subject"),
                    ("metadataHeaders", "Date"),
                ]
            )
        )
        found.append(_mail(message))
    log.info("google_read", kind="mail", count=len(found))
    return found


def read_chat(*, limit: int = 5) -> list[ChatLine]:
    cap = _clamp(limit)
    filt = 'space_type = "SPACE" OR space_type = "GROUP_CHAT" OR space_type = "DIRECT_MESSAGE"'
    listed = _get(_qs("https://chat.googleapis.com/v1/spaces", {"pageSize": cap, "filter": filt}))
    lines: list[ChatLine] = []
    first: GoogleError | None = None
    for space in (listed.get("spaces") or [])[:cap]:
        if not isinstance(space, dict):
            continue
        name = str(space.get("name") or "")
        if _SPACE.fullmatch(name) is None:
            continue
        try:
            messages = _get(
                _qs(
                    f"https://chat.googleapis.com/v1/{name}/messages",
                    {"pageSize": 1, "orderBy": "createTime desc"},
                )
            )
        except GoogleError as exc:
            first = first or exc
            continue
        rows = messages.get("messages") or []
        label = _space_label(space, name)
        if not rows:
            lines.append(ChatLine(label, "", "(no recent message)", ""))
            continue
        row = rows[0] if isinstance(rows[0], dict) else {}
        raw_sender = row.get("sender")
        sender = raw_sender if isinstance(raw_sender, dict) else {}
        text = row.get("text")
        lines.append(
            ChatLine(
                label,
                str(sender.get("displayName") or sender.get("name") or "")[:120],
                _squash(text if isinstance(text, str) and text.strip() else "(no text)")[:300],
                str(row.get("createTime") or "")[:40],
            )
        )
    if not lines and first is not None:
        raise first
    log.info("google_read", kind="chat", count=len(lines))
    return lines


def read_calendar(*, days: int = 7, limit: int = 8) -> CalendarView:
    days = max(1, min(days, 14))
    cap = _clamp(limit)
    items = _calendars()
    names: list[str] = []
    events: list[Event] = []
    first: GoogleError | None = None
    now = datetime.now(UTC)
    window = {
        "singleEvents": "true",
        "orderBy": "startTime",
        "timeMin": _stamp(now),
        "timeMax": _stamp(now + timedelta(days=days)),
        "maxResults": cap,
    }
    for item in items:
        cal_id = "primary" if item.get("primary") is True else str(item.get("id") or "")
        title = str(item.get("summary") or cal_id)[:120]
        if _CAL_ID.fullmatch(cal_id) is None or ".." in cal_id:
            continue
        names.append(title)
        try:
            body = _get(_qs(f"{_CAL}/calendars/{cal_id}/events", window))
        except GoogleError as exc:
            first = first or exc
            continue
        for row in body.get("items") or []:
            if isinstance(row, dict):
                events.append(_event(row, title))
    if first is not None and not events:
        raise first
    events.sort(key=lambda ev: ev.start)
    log.info("google_read", kind="calendar", count=len(events[:cap]))
    return CalendarView(names, events[:cap])


def send_mail(to: str, subject: str, body: str) -> str:
    recipient = _one_line(to, "recipient")
    title = _one_line(subject, "subject")
    if "@" not in recipient or any(c.isspace() for c in recipient):
        raise GoogleError("that recipient is not an email address")
    mime = f"To: {recipient}\r\nSubject: {title}\r\n"
    mime += "Content-Type: text/plain; charset=utf-8\r\n\r\n"
    mime += body
    raw = base64.urlsafe_b64encode(mime.encode()).decode().rstrip("=")
    sent = _post_json(f"{_GMAIL}/messages/send", {"raw": raw})
    log.info("google_write", kind="mail_send")
    return str(sent.get("id") or "sent")


def add_event(summary: str, start: str, end: str = "") -> str:
    title = _one_line(summary, "summary")
    begin = _moment(start)
    finish = _moment(end) if end.strip() else _plus_minutes(begin, 30)
    created = _post_json(
        f"{_CAL}/calendars/primary/events",
        {
            "summary": title,
            "start": {"dateTime": begin},
            "end": {"dateTime": finish},
            "reminders": {"useDefault": True},
        },
    )
    log.info("google_write", kind="calendar_add")
    return str(created.get("id") or "created")


def send_chat(space: str, text: str) -> str:
    name = _space_of(space)
    if not text.strip():
        raise GoogleError("the Chat message is empty")
    sent = _post_json(
        f"https://chat.googleapis.com/v1/{name}/messages",
        {"text": text.strip()[:2000]},
    )
    log.info("google_write", kind="chat_send")
    return str(sent.get("name") or "sent")


def probe() -> Report:
    """One read of the account, inbox, Chat, and upcoming events."""
    errors: dict[str, str] = {}
    account = _section(errors, "account", read_account, "")
    mail = _section(errors, "mail", lambda: mail_lines(read_mail("in:inbox", limit=5)), [])
    chat = _section(errors, "chat", lambda: chat_lines(read_chat(limit=5)), [])
    calendar = _section(
        errors, "calendar", lambda: calendar_lines(read_calendar(days=7, limit=8)), []
    )
    email = account if isinstance(account, str) else ""
    return Report(email, mail, chat, calendar, errors)


def mail_lines(items: list[Mail]) -> list[str]:
    return [f"{m.when} | {m.sender} | {m.subject} | {m.snippet}" for m in items]


def chat_lines(items: list[ChatLine]) -> list[str]:
    return [f"{c.when} | {c.space} | {c.sender} | {c.text}".strip(" |") for c in items]


def calendar_lines(view: CalendarView) -> list[str]:
    lines = [f"calendar: {name}" for name in view.calendars]
    for ev in view.events:
        lines.append(f"{ev.start} | {ev.calendar} | {ev.summary} | {ev.where}".rstrip(" |"))
    return lines


def _calendars() -> list[dict[str, Any]]:
    """calendar.events can read events, not the calendar list. A 403 falls back to primary."""
    try:
        listed = _get(_qs(f"{_CAL}/users/me/calendarList", {"maxResults": 10}))
    except GoogleError as exc:
        if "403" not in str(exc):
            raise
        return [{"id": "primary", "summary": "primary"}]
    items = [row for row in (listed.get("items") or []) if isinstance(row, dict)][:5]
    return items or [{"id": "primary", "summary": "primary"}]


def scan_line(line: str) -> str | None:
    if _PASTED_SECRET.search(line):
        return "it failed the secret scan"
    try:
        dirty = bool(scan_text(line))
    except OmertaError as exc:
        return f"the secret scan couldn't run ({exc})"
    if dirty:
        return "it failed the secret scan"
    return None


def render(lines: list[str], check: Callable[[str], str | None]) -> Shown:
    """Drop lines the check refuses. A down scanner withholds everything."""
    if not lines:
        return Shown("(none)", 0)
    pasted = any(_PASTED_SECRET.search(line) for line in lines)
    problem = "secret" if pasted else check("\n".join(lines))
    if problem is None:
        return Shown("\n".join(lines), len(lines))
    if "couldn't run" in problem:
        return Shown("withheld: the secret scan couldn't run", 0)
    kept: list[str] = []
    hidden = 0
    for line in lines:
        item = "secret" if _PASTED_SECRET.search(line) else check(line)
        if item:
            if "couldn't run" in item:
                return Shown("withheld: the secret scan couldn't run", 0)
            hidden += 1
            continue
        kept.append(line)
    if not kept:
        return Shown(f"{hidden} withheld" if hidden else "(none)", 0)
    if hidden:
        kept.append(f"{hidden} withheld")
    return Shown("\n".join(kept), len(kept) - (1 if hidden else 0))


def _section[T](errors: dict[str, str], name: str, fn: Callable[[], T], empty: T) -> T:
    try:
        return fn()
    except NotConnected:
        raise
    except GoogleError as exc:
        errors[name] = str(exc)
        return empty


def _mail(message: dict[str, Any]) -> Mail:
    raw_payload = message.get("payload")
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    headers: dict[str, str] = {}
    for header in payload.get("headers") or []:
        if isinstance(header, dict):
            headers[str(header.get("name") or "").lower()] = str(header.get("value") or "")
    return Mail(
        headers.get("from", "")[:200],
        (headers.get("subject") or "(no subject)")[:200],
        headers.get("date", "")[:80],
        _squash(unescape(str(message.get("snippet") or "")))[:300],
    )


def _event(row: dict[str, Any], calendar: str) -> Event:
    raw_start = row.get("start")
    start = raw_start if isinstance(raw_start, dict) else {}
    return Event(
        calendar[:120],
        str(row.get("summary") or "(no title)")[:200],
        str(start.get("dateTime") or start.get("date") or "")[:40],
        str(row.get("location") or "")[:120],
    )


def _space_label(space: dict[str, Any], name: str) -> str:
    label = str(space.get("displayName") or "").strip()
    kind = str(space.get("spaceType") or "")
    if not label and kind == "DIRECT_MESSAGE":
        label = "direct message"
    if not label and kind == "GROUP_CHAT":
        label = "group chat"
    return f"{label or kind or 'chat'} [{name}]"[:180]


def _space_of(value: str) -> str:
    match = _SPACE.search(value.strip())
    if match is None:
        raise GoogleError("that is not a Chat space")
    return match.group(0)


def _moment(value: str) -> str:
    text = value.strip()
    if _WHEN.fullmatch(text) is None:
        raise GoogleError("the time has to look like 2026-10-29T15:00:00-07:00")
    if text.endswith("Z") or "+" in text[10:] or "-" in text[10:]:
        return text
    return text + "Z"


def _plus_minutes(start: str, minutes: int) -> str:
    when = datetime.fromisoformat(start.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (when + timedelta(minutes=minutes)).isoformat()


def _one_line(value: str, what: str) -> str:
    cleaned = value.strip()
    if not cleaned or any(c in cleaned for c in "\r\n"):
        raise GoogleError(f"the {what} has to be one line")
    return cleaned


def _squash(text: str) -> str:
    return " ".join(text.split())


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clamp(limit: int) -> int:
    return max(1, min(limit, 8))


def _qs(base: str, params: dict[str, object]) -> str:
    return base + "?" + urlencode({key: str(value) for key, value in params.items()})


def _client() -> tuple[str, str]:
    client_id = keys.get(CLIENT_ID) or ""
    client_secret = keys.get(CLIENT_SECRET) or ""
    try:
        _check_client(client_id, client_secret)
    except GoogleError as exc:
        raise NotConnected(_MISSING) from exc
    return client_id, client_secret


def _check_client(client_id: str, client_secret: str) -> None:
    if client_id.strip() != client_id or not client_id.endswith(".apps.googleusercontent.com"):
        raise GoogleError("that is not a Google OAuth client id")
    if len(client_secret) < 10 or client_secret.strip() != client_secret:
        raise GoogleError("that is not a Google OAuth client secret")
    if any(c in client_secret for c in '\r\n"\\'):
        raise GoogleError("that is not a Google OAuth client secret")


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _auth_url(*, client_id: str, redirect: str, state: str, challenge: str) -> str:
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "include_granted_scopes": "true",
        }
    )
    return _AUTH_URL + "?" + query


def _open_browser(url: str) -> None:
    print(url, flush=True)
    try:
        subprocess.run(["open", url], check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return


def _remember(token: str, expires_in: int) -> None:
    global _TOKEN
    _TOKEN = (token, time.time() + max(expires_in, 30))


def access_token() -> str:
    global _TOKEN
    if _TOKEN is not None and _TOKEN[1] > time.time() + 30:
        return _TOKEN[0]
    refresh = keys.get(REFRESH) or ""
    client_id, client_secret = _client()
    if not refresh:
        raise NotConnected("Google isn't connected. Run `borgata jimmy google connect`.")
    granted = _form(
        TOKEN_URL,
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        },
    )
    token = str(granted.get("access_token") or "")
    if not token:
        raise GoogleError("Google did not return an access token. Connect again.")
    _remember(token, int(granted.get("expires_in") or 300))
    return token


def _get(url: str, *, retry: bool = True) -> dict[str, Any]:
    status, text = _transport("GET", url, {"Authorization": f"Bearer {access_token()}"}, None)
    if status == 401 and retry:
        reset_cache()
        return _get(url, retry=False)
    return _json(status, text)


def _post_json(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    status, text = _transport(
        "POST",
        url,
        {"Authorization": f"Bearer {access_token()}", "Content-Type": "application/json"},
        json.dumps(payload),
    )
    return _json(status, text)


def _form(url: str, fields: dict[str, str]) -> dict[str, Any]:
    status, text = _transport(
        "POST",
        url,
        {"Content-Type": "application/x-www-form-urlencoded"},
        urlencode(fields),
    )
    data = _json(status, text)
    if str(data.get("error") or "") == "invalid_grant":
        raise GoogleError(_EXPIRED)
    return data


def _json(status: int, text: str) -> dict[str, Any]:
    try:
        data = json.loads(text) if text else {}
    except json.JSONDecodeError as exc:
        raise GoogleError(f"Google answered {status} with no JSON") from exc
    if not isinstance(data, dict):
        raise GoogleError("Google answered in an unexpected shape")
    if status < 200 or status >= 300:
        raise GoogleError(_error_message(status, data))
    return data


def _error_message(status: int, data: dict[str, Any]) -> str:
    err = data.get("error")
    if isinstance(err, str) and err == "invalid_grant":
        return _EXPIRED
    if isinstance(err, dict):
        msg = str(err.get("message") or err.get("status") or "")
    elif isinstance(err, str):
        msg = str(data.get("error_description") or err)
    else:
        msg = ""
    msg = " ".join(msg.split())[:180]
    return f"Google answered {status}" + (f": {msg}" if msg else "")


def _transport(method: str, url: str, headers: dict[str, str], body: str | None) -> tuple[int, str]:
    return _curl(method, url, headers=headers, body=body)


def _require(url: str) -> None:
    parsed = urlparse(url)
    bad_port = parsed.port not in (None, 443)
    if parsed.scheme != "https" or parsed.username or parsed.password or bad_port:
        raise GoogleError("that address is not a Google API Jimmy uses")
    if any(c in url for c in '"\\\r\n '):
        raise GoogleError("that address is not a Google API Jimmy uses")
    if not any(url.startswith(prefix) for prefix in _PREFIXES):
        raise GoogleError("that address is not a Google API Jimmy uses")


def _curl(method: str, url: str, *, headers: dict[str, str], body: str | None) -> tuple[int, str]:
    _require(url)
    if method not in {"GET", "POST"}:
        raise GoogleError("unsupported method")
    for value in headers.values():
        if any(c in value for c in '"\\\r\n'):
            raise GoogleError("refusing a header that cannot be passed safely")
    cfg_name = _temp("cfg")
    out_name = _temp("out")
    body_name = _temp("body") if body is not None else ""
    try:
        lines = [
            "silent",
            "show-error",
            "globoff",
            "max-time = 20",
            "max-redirs = 0",
            f"request = {method}",
            f'url = "{url}"',
            f'output = "{out_name}"',
            'write-out = "%{http_code}"',
        ]
        if body is not None:
            Path(body_name).write_text(body)
            lines.append(f'data = "@{body_name}"')
        lines.extend(f'header = "{key}: {value}"' for key, value in headers.items())
        Path(cfg_name).write_text("\n".join(lines) + "\n")
        try:
            proc = subprocess.run(
                ["curl", "--config", cfg_name],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise GoogleError("curl could not run") from exc
        code_text = (proc.stdout or "").strip()
        try:
            code = int(code_text)
        except ValueError:
            raise GoogleError(_curl_failed(proc)) from None
        if code == 0:
            raise GoogleError(_curl_failed(proc))
        raw = Path(out_name).read_bytes()[:1_000_000]
        return code, raw.decode("utf-8", errors="replace")
    finally:
        for name in (cfg_name, out_name, body_name):
            if name:
                Path(name).unlink(missing_ok=True)


def _temp(kind: str) -> str:
    fd, name = tempfile.mkstemp(prefix=f"borgata-google-{kind}-")
    os.close(fd)
    os.chmod(name, 0o600)
    return name


def _curl_failed(proc: subprocess.CompletedProcess[str]) -> str:
    err = " ".join((proc.stderr or "").split())[:180]
    if "Bearer" in err or "client_secret" in err:
        err = ""
    return "Google did not answer" + (f": {err}" if err else "")


class _Once(HTTPServer):
    def __init__(
        self, server_address: tuple[str, int], handler: type[BaseHTTPRequestHandler]
    ) -> None:
        super().__init__(server_address, handler)
        self.expected_state = ""
        self.code: str | None = None
        self.denied: str | None = None


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        server = self.server
        if not isinstance(server, _Once):
            self._reply(500, b"no")
            return
        parsed = urlparse(self.path)
        if parsed.path == "/favicon.ico":
            self._reply(404, b"")
            return
        params = parse_qs(parsed.query)
        err = (params.get("error") or [""])[0]
        if err:
            if err == "access_denied":
                server.denied = "Don declined the Google prompt"
            else:
                server.denied = "Google refused the prompt"
            self._reply(400, b"Jimmy did not connect. You can close this tab.")
            return
        state = (params.get("state") or [""])[0]
        code = (params.get("code") or [""])[0]
        same_len = len(state) == len(server.expected_state)
        same = same_len and secrets.compare_digest(state, server.expected_state)
        if not same or not _code_ok(code):
            server.denied = "Google returned an unexpected response"
            self._reply(400, b"Jimmy did not connect. You can close this tab.")
            return
        server.code = code
        self._reply(200, b"Jimmy is connected. You can close this tab.")

    def log_message(self, format: str, *args: object) -> None:
        return

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _code_ok(code: str) -> bool:
    return bool(code) and len(code) <= 512 and not any(c.isspace() for c in code)


def _wait(server: _Once, timeout_s: float) -> str:
    deadline = time.monotonic() + timeout_s
    server.timeout = 1
    while time.monotonic() < deadline:
        server.handle_request()
        if server.code:
            return server.code
        if server.denied:
            raise GoogleError(server.denied)
    raise GoogleError("the Google prompt timed out")
