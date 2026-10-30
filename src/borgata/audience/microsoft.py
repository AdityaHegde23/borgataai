"""Outlook mail, Teams chat, and Outlook calendar for Jimmy.

The Entra application id and the refresh token live in the Keychain. A client
secret is optional: a public desktop client uses PKCE and has none. An access
token stays in memory for this process. The consent includes write (send mail,
post in a chat, create an event). The ledger records the kind and the count,
never the words. Team channel history is not in this grant.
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
from urllib.parse import parse_qs, quote, urlencode, urlparse

import structlog

from borgata import keys

log = structlog.get_logger(__name__)

CLIENT_ID = "microsoft_client_id"
CLIENT_SECRET = "microsoft_client_secret"
TENANT = "microsoft_tenant"
REFRESH = "microsoft_refresh_token"
GRAPH = "https://graph.microsoft.com/v1.0"
_EXPIRED = "the Outlook connection expired. Run `borgata jimmy microsoft connect` again."
_MISSING = (
    "Outlook isn't connected. Run `borgata jimmy microsoft setup`, "
    "then `borgata jimmy microsoft connect`."
)

# Write is in the grant. A read check uses the same token.
# Short names are Graph delegated scopes, not application permissions.
SCOPES = (
    "openid",
    "profile",
    "email",
    "offline_access",
    "User.Read",
    "Mail.ReadWrite",
    "Mail.Send",
    "Calendars.ReadWrite",
    "Chat.ReadWrite",
)
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_TENANT = re.compile(r"^(?:common|organizations|consumers|" + _GUID.pattern[1:-1] + r")$")
_CHAT_ID = re.compile(r"(?:19|48):[A-Za-z0-9:@._\-]{8,200}")
_WHEN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?$")
_TAG = re.compile(r"<[^>]+>")

_TOKEN: tuple[str, float] | None = None


class MicrosoftError(RuntimeError):
    """Microsoft refused the call, or Jimmy is not connected."""


class NotConnected(MicrosoftError):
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


def reset_cache() -> None:
    global _TOKEN
    _TOKEN = None


def connected() -> bool:
    return bool(keys.get(REFRESH))


def status_text() -> str:
    client = bool(keys.get(CLIENT_ID))
    secret = bool(keys.get(CLIENT_SECRET))
    tenant = keys.get(TENANT) or "common"
    refresh = bool(keys.get(REFRESH))
    return "\n".join(
        [
            f"client: {'stored' if client else 'missing'}",
            f"secret: {'stored' if secret else 'none'}",
            f"tenant: {tenant if _TENANT.fullmatch(tenant) else 'common'}",
            f"refresh token: {'stored' if refresh else 'missing'}",
        ]
    )


def disconnect() -> None:
    """Drop the refresh token. The application id stays."""
    keys.delete(REFRESH)
    reset_cache()


def load_client(path: Path) -> tuple[str, str, str]:
    """Application id, optional secret, and tenant from a JSON file."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise MicrosoftError(f"that client file couldn't be read ({exc})") from exc
    if not isinstance(raw, dict) or "installed" in raw or "web" in raw:
        raise MicrosoftError("that is a Google client. Outlook wants an Entra application id.")
    client_id = str(raw.get("clientId") or raw.get("client_id") or raw.get("appId") or "")
    secret = str(raw.get("clientSecret") or raw.get("client_secret") or "")
    tenant = str(raw.get("tenantId") or raw.get("tenant") or "common")
    _check_client(client_id, secret)
    _check_tenant(tenant)
    return client_id, secret, tenant


def store_client(client_id: str, secret: str = "", tenant: str = "common") -> None:
    _check_client(client_id, secret)
    _check_tenant(tenant)
    keys.put(CLIENT_ID, client_id)
    keys.put(TENANT, tenant)
    if secret:
        keys.put(CLIENT_SECRET, secret)
    else:
        keys.delete(CLIENT_SECRET)
    reset_cache()
    log.info("microsoft_client_stored")


def connect(*, opener: Callable[[str], None] | None = None, timeout_s: float = 180) -> str:
    """Browser consent. Stores the refresh token and returns the account email."""
    client_id, _secret, tenant = _client()
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    server = _Once(("127.0.0.1", 0), _Handler)
    try:
        bound = server.server_address
        redirect = f"http://{bound[0]}:{int(bound[1])}/"
        server.expected_state = state
        url = _auth_url(
            tenant=tenant,
            client_id=client_id,
            redirect=redirect,
            state=state,
            challenge=challenge,
        )
        threading.Thread(target=lambda: (opener or _open_browser)(url), daemon=True).start()
        code = _wait(server, timeout_s)
    finally:
        server.server_close()
    granted = _form(
        _token_url(tenant),
        _token_fields(
            {
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect,
            }
        ),
    )
    refresh = str(granted.get("refresh_token") or "")
    access = str(granted.get("access_token") or "")
    if not refresh or not access:
        raise MicrosoftError(
            "Microsoft did not return a refresh token. Connect again and choose Accept."
        )
    keys.put(REFRESH, refresh)
    _remember(access, int(granted.get("expires_in") or 300))
    log.info("microsoft_connected")
    return read_account()


def read_account() -> str:
    data = _get(_qs(f"{GRAPH}/me", {"$select": "mail,userPrincipalName"}))
    email = str(data.get("mail") or data.get("userPrincipalName") or "").strip()
    if "@" not in email:
        raise MicrosoftError("Microsoft did not say which account this is")
    return email


def read_mail(query: str = "in:inbox", *, limit: int = 6) -> list[Mail]:
    cap = _clamp(limit)
    select = "from,subject,receivedDateTime,bodyPreview"
    q = query.strip() or "in:inbox"
    if q.lower() in {"in:inbox", "inbox"}:
        url = _qs(
            f"{GRAPH}/me/mailFolders/inbox/messages",
            {"$top": cap, "$select": select, "$orderby": "receivedDateTime desc"},
        )
        listed = _get(url)
    else:
        url = _qs(
            f"{GRAPH}/me/messages",
            {"$top": cap, "$select": select, "$search": f'"{_search_term(q)}"'},
        )
        listed = _get(url, headers={"ConsistencyLevel": "eventual"})
    found = [_mail(row) for row in _rows(listed)[:cap]]
    log.info("microsoft_read", kind="mail", count=len(found))
    return found


def read_chat(*, limit: int = 5) -> list[ChatLine]:
    """1:1 and group chats. Channel history is a different permission."""
    cap = _clamp(limit)
    url = _qs(
        f"{GRAPH}/me/chats",
        {
            "$top": cap,
            "$expand": "lastMessagePreview",
            "$select": "id,topic,chatType,lastMessagePreview",
        },
    )
    try:
        listed = _get(url)
    except MicrosoftError as exc:
        if "400" not in str(exc):
            raise
        listed = _get(_qs(f"{GRAPH}/me/chats", {"$top": cap, "$select": "id,topic,chatType"}))
    lines = [line for row in _rows(listed)[:cap] if (line := _chat_line(row)) is not None]
    log.info("microsoft_read", kind="chat", count=len(lines))
    return lines


def read_calendar(*, days: int = 7, limit: int = 8) -> CalendarView:
    span = max(1, min(days, 14))
    start = datetime.now(UTC).replace(microsecond=0)
    end = start + timedelta(days=span)
    listed = _get(
        _qs(
            f"{GRAPH}/me/calendarView",
            {
                "startDateTime": _stamp(start),
                "endDateTime": _stamp(end),
                "$top": _clamp(limit),
                "$select": "subject,start,location",
                "$orderby": "start/dateTime",
            },
        )
    )
    events = [_event(row) for row in _rows(listed)[: _clamp(limit)]]
    log.info("microsoft_read", kind="calendar", count=len(events))
    return CalendarView(["primary"], events)


def send_mail(to: str, subject: str, body: str) -> str:
    recipient = _one_line(to, "recipient")
    title = _one_line(subject, "subject")
    bad = any(c.isspace() for c in recipient) or any(c in recipient for c in "<>")
    if "@" not in recipient or bad:
        raise MicrosoftError("that recipient is not an email address")
    _post_json(
        f"{GRAPH}/me/sendMail",
        {
            "message": {
                "subject": title,
                "body": {"contentType": "Text", "content": body},
                "toRecipients": [{"emailAddress": {"address": recipient}}],
            }
        },
    )
    log.info("microsoft_write", kind="mail_send")
    return "sent"


def send_chat(space: str, text: str) -> str:
    chat_id = chat_target(space)
    sent = _post_json(
        f"{GRAPH}/me/chats/{quote(chat_id, safe='')}/messages",
        {"body": {"contentType": "text", "content": _one_line(text, "message")}},
    )
    log.info("microsoft_write", kind="chat_send")
    return str(sent.get("id") or "sent")


def add_event(summary: str, start: str, end: str = "") -> str:
    title = _one_line(summary, "summary")
    begin = _as_utc(_moment(start))
    finish = _as_utc(_moment(end)) if end.strip() else _plus_minutes(begin, 30)
    created = _post_json(
        f"{GRAPH}/me/events",
        {
            "subject": title,
            "start": {"dateTime": begin, "timeZone": "UTC"},
            "end": {"dateTime": finish, "timeZone": "UTC"},
            "isReminderOn": True,
            "reminderMinutesBeforeStart": 15,
        },
    )
    log.info("microsoft_write", kind="calendar_add")
    return str(created.get("id") or "created")


def probe() -> Report:
    """One read of the account, inbox, Teams chats, and upcoming events."""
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


def teams_chat(value: str) -> bool:
    return _CHAT_ID.fullmatch(value.strip()) is not None


def chat_target(value: str) -> str:
    match = _CHAT_ID.search(value.strip())
    if match is None:
        raise MicrosoftError("that is not a Teams chat")
    return match.group(0)


def _section[T](errors: dict[str, str], name: str, fn: Callable[[], T], empty: T) -> T:
    try:
        return fn()
    except NotConnected:
        raise
    except MicrosoftError as exc:
        errors[name] = str(exc)
        return empty


def _rows(listed: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in (listed.get("value") or []) if isinstance(row, dict)]


def _mail(row: dict[str, Any]) -> Mail:
    raw_from = row.get("from")
    sender_obj = raw_from if isinstance(raw_from, dict) else {}
    raw_email = sender_obj.get("emailAddress")
    email = raw_email if isinstance(raw_email, dict) else {}
    name = str(email.get("name") or "")
    address = str(email.get("address") or "")
    sender = f"{name} <{address}>".strip() if address else name
    return Mail(
        sender[:200],
        str(row.get("subject") or "(no subject)")[:200],
        str(row.get("receivedDateTime") or "")[:40],
        _plain(str(row.get("bodyPreview") or ""))[:300],
    )


def _chat_line(chat: dict[str, Any]) -> ChatLine | None:
    chat_id = str(chat.get("id") or "")
    if not teams_chat(chat_id):
        return None
    topic = str(chat.get("topic") or "").strip()
    kind = str(chat.get("chatType") or "")
    if not topic and kind == "oneOnOne":
        topic = "direct message"
    if not topic and kind == "group":
        topic = "group chat"
    raw_preview = chat.get("lastMessagePreview")
    preview = raw_preview if isinstance(raw_preview, dict) else {}
    raw_body = preview.get("body")
    body = raw_body if isinstance(raw_body, dict) else {}
    text = _plain(str(body.get("content") or ""))[:300] or "(no recent message)"
    return ChatLine(
        f"{topic or kind or 'chat'} [{chat_id}]"[:180],
        _who(preview.get("from")),
        text,
        str(preview.get("createdDateTime") or "")[:40],
    )


def _who(raw: object) -> str:
    if not isinstance(raw, dict):
        return ""
    user = raw.get("user")
    if isinstance(user, dict) and user.get("displayName"):
        return str(user["displayName"])[:120]
    app = raw.get("application")
    if isinstance(app, dict):
        return str(app.get("displayName") or "")[:120]
    return ""


def _event(row: dict[str, Any]) -> Event:
    raw_start = row.get("start")
    start = raw_start if isinstance(raw_start, dict) else {}
    raw_loc = row.get("location")
    loc = raw_loc if isinstance(raw_loc, dict) else {}
    return Event(
        "primary",
        str(row.get("subject") or "(no title)")[:200],
        str(start.get("dateTime") or "")[:40],
        str(loc.get("displayName") or "")[:120],
    )


def _plain(value: str) -> str:
    return " ".join(unescape(_TAG.sub(" ", value)).split())


def _search_term(query: str) -> str:
    return query.replace('"', " ").replace("\\", " ")[:120]


def _moment(value: str) -> str:
    text = value.strip()
    if _WHEN.fullmatch(text) is None:
        raise MicrosoftError("the time has to look like 2026-10-29T15:00:00-07:00")
    if text.endswith("Z") or "+" in text[10:] or "-" in text[10:]:
        return text
    return text + "Z"


def _as_utc(value: str) -> str:
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def _plus_minutes(start: str, minutes: int) -> str:
    when = datetime.fromisoformat(start + "+00:00")
    return (when + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _one_line(value: str, what: str) -> str:
    cleaned = value.strip()
    if not cleaned or any(c in cleaned for c in "\r\n"):
        raise MicrosoftError(f"the {what} has to be one line")
    return cleaned


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clamp(limit: int) -> int:
    return max(1, min(limit, 8))


def _qs(base: str, params: dict[str, object]) -> str:
    return base + "?" + urlencode({key: str(value) for key, value in params.items()})


def _client() -> tuple[str, str, str]:
    client_id = keys.get(CLIENT_ID) or ""
    secret = keys.get(CLIENT_SECRET) or ""
    tenant = keys.get(TENANT) or "common"
    try:
        _check_client(client_id, secret)
        _check_tenant(tenant)
    except MicrosoftError as exc:
        raise NotConnected(_MISSING) from exc
    return client_id, secret, tenant


def _check_client(client_id: str, secret: str) -> None:
    if _GUID.fullmatch(client_id) is None:
        raise MicrosoftError("that is not an Entra application id")
    if not secret:
        return
    if len(secret) < 10 or secret.strip() != secret or any(c in secret for c in '\r\n"\\'):
        raise MicrosoftError("that is not a client secret")


def _check_tenant(tenant: str) -> None:
    if _TENANT.fullmatch(tenant) is None:
        raise MicrosoftError("that is not a tenant id")


def _token_url(tenant: str) -> str:
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"


def _token_fields(extra: dict[str, str]) -> dict[str, str]:
    client_id, secret, _tenant = _client()
    fields = {"client_id": client_id, "scope": " ".join(SCOPES), **extra}
    if secret:
        fields["client_secret"] = secret
    return fields


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _auth_url(*, tenant: str, client_id: str, redirect: str, state: str, challenge: str) -> str:
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "response_mode": "query",
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "consent",
        }
    )
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?{query}"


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
    _client_id, _secret, tenant = _client()
    if not refresh:
        raise NotConnected("Outlook isn't connected. Run `borgata jimmy microsoft connect`.")
    granted = _form(
        _token_url(tenant),
        _token_fields({"grant_type": "refresh_token", "refresh_token": refresh}),
    )
    access = str(granted.get("access_token") or "")
    if not access:
        raise MicrosoftError(_EXPIRED)
    rotated = str(granted.get("refresh_token") or "")
    if rotated:
        keys.put(REFRESH, rotated)
    _remember(access, int(granted.get("expires_in") or 300))
    return access


def _get(url: str, *, headers: dict[str, str] | None = None, retry: bool = True) -> dict[str, Any]:
    sent = {"Authorization": f"Bearer {access_token()}"}
    if headers:
        sent.update(headers)
    status, text = _transport("GET", url, sent, None)
    if status == 401 and retry:
        reset_cache()
        return _get(url, headers=headers, retry=False)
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
        raise MicrosoftError(_EXPIRED)
    return data


def _json(status: int, text: str) -> dict[str, Any]:
    try:
        data = json.loads(text) if text else {}
    except json.JSONDecodeError as exc:
        raise MicrosoftError(f"Microsoft answered {status} with no JSON") from exc
    if not isinstance(data, dict):
        raise MicrosoftError("Microsoft answered in an unexpected shape")
    if status < 200 or status >= 300:
        raise MicrosoftError(_error_message(status, data))
    return data


def _error_message(status: int, data: dict[str, Any]) -> str:
    err = data.get("error")
    if isinstance(err, str) and err == "invalid_grant":
        return _EXPIRED
    if isinstance(err, dict):
        msg = str(err.get("message") or err.get("code") or "")
    elif isinstance(err, str):
        msg = str(data.get("error_description") or err)
    else:
        msg = ""
    msg = _safe(msg)
    return f"Microsoft answered {status}" + (f": {msg}" if msg else "")


def _safe(msg: str) -> str:
    if any(word in msg for word in ("Bearer", "refresh_token", "client_secret")):
        return ""
    return " ".join(msg.split())[:180]


def _transport(method: str, url: str, headers: dict[str, str], body: str | None) -> tuple[int, str]:
    return _curl(method, url, headers=headers, body=body)


def _prefixes() -> tuple[str, str]:
    _client_id, _secret, tenant = _client()
    return (_token_url(tenant), f"{GRAPH}/")


def _require(url: str) -> None:
    parsed = urlparse(url)
    bad_port = parsed.port not in (None, 443)
    if parsed.scheme != "https" or parsed.username or parsed.password or bad_port:
        raise MicrosoftError("that address is not a Microsoft API Jimmy uses")
    if any(c in url for c in '"\\\r\n '):
        raise MicrosoftError("that address is not a Microsoft API Jimmy uses")
    try:
        prefixes = _prefixes()
    except NotConnected as exc:
        raise MicrosoftError("that address is not a Microsoft API Jimmy uses") from exc
    if not any(url.startswith(prefix) for prefix in prefixes):
        raise MicrosoftError("that address is not a Microsoft API Jimmy uses")


def _curl(method: str, url: str, *, headers: dict[str, str], body: str | None) -> tuple[int, str]:
    _require(url)
    if method not in {"GET", "POST"}:
        raise MicrosoftError("unsupported method")
    for value in headers.values():
        if any(c in value for c in '"\\\r\n'):
            raise MicrosoftError("refusing a header that cannot be passed safely")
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
            raise MicrosoftError("curl could not run") from exc
        code_text = (proc.stdout or "").strip()
        try:
            code = int(code_text)
        except ValueError:
            raise MicrosoftError(_curl_failed(proc)) from None
        if code == 0:
            raise MicrosoftError(_curl_failed(proc))
        raw = Path(out_name).read_bytes()[:1_000_000]
        return code, raw.decode("utf-8", errors="replace")
    finally:
        for name in (cfg_name, out_name, body_name):
            if name:
                Path(name).unlink(missing_ok=True)


def _temp(kind: str) -> str:
    fd, name = tempfile.mkstemp(prefix=f"borgata-ms-{kind}-")
    os.close(fd)
    os.chmod(name, 0o600)
    return name


def _curl_failed(proc: subprocess.CompletedProcess[str]) -> str:
    err = _safe(proc.stderr or "")
    return "Microsoft did not answer" + (f": {err}" if err else "")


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
                server.denied = "Don declined the Microsoft prompt"
            else:
                server.denied = "Microsoft refused the prompt"
            self._reply(400, b"Jimmy did not connect. You can close this tab.")
            return
        state = (params.get("state") or [""])[0]
        code = (params.get("code") or [""])[0]
        same_len = len(state) == len(server.expected_state)
        same = same_len and secrets.compare_digest(state, server.expected_state)
        if not same or not _code_ok(code):
            server.denied = "Microsoft returned an unexpected response"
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
    return bool(code) and len(code) <= 2048 and not any(c.isspace() for c in code)


def _wait(server: _Once, timeout_s: float) -> str:
    deadline = time.monotonic() + timeout_s
    server.timeout = 1
    while time.monotonic() < deadline:
        server.handle_request()
        if server.code:
            return server.code
        if server.denied:
            raise MicrosoftError(server.denied)
    raise MicrosoftError("the Microsoft prompt timed out")
