"""Audience tools. Family tools stay bound to the Underboss dossier.

The notebook functions stay for the private store. The Audience turn does not
offer them: Cognee is the memory book, and `recall` reads it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from borgata import omerta_watch
from borgata.agentshell import Tool
from borgata.audience import checks, google, microsoft
from borgata.clock import now_iso
from borgata.db import ledger
from borgata.db.tx import transaction
from borgata.underboss.agent import guards
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.tools import (
    BY_NAME,
    Fact,
    Page,
    Query,
    SetFact,
    UpdatePage,
    _text,
)

NOTEBOOK = (
    "search_notebook",
    "read_notebook",
    "update_notebook",
    "read_notebook_fact",
    "set_notebook_fact",
)


def search_notebook(ctx: UnderbossContext, a: Query) -> str:
    hits = [
        {"page": h.page, "summary": h.summary, "snippet": h.snippet}
        for h in ctx.notebook.search(a.query)
    ]
    return _text(hits or "no matching pages")


def read_notebook(ctx: UnderbossContext, a: Page) -> str:
    return ctx.notebook.read_page(a.page).text


def update_notebook(ctx: UnderbossContext, a: UpdatePage) -> str:
    wrote = ctx.notebook.update_page(a.page, a.content, a.sources, kind=a.kind, summary=a.summary)
    return f"{'created' if wrote.created else 'updated'} {wrote.page}"


def read_notebook_fact(ctx: UnderbossContext, a: Fact) -> str:
    value = ctx.notebook.read_fact(a.key)
    return _text(value if value is not None else "no such fact")


def set_notebook_fact(ctx: UnderbossContext, a: SetFact) -> str:
    ctx.notebook.set_fact(a.key, a.value)
    return f"fact {a.key} set"


class AnswerAudience(BaseModel):
    question_id: str
    text: str = Field(max_length=guards.ANSWER_CAP)
    spoken: str = Field(max_length=guards.SPOKEN_CAP)
    follow: Literal["high", "mid", "low"] = "low"


def answer_audience(ctx: UnderbossContext, a: AnswerAudience) -> str:
    """Close one Audience question. `spoken` is what Jimmy says out loud."""
    row = ctx.conn.execute(
        "SELECT status, channel FROM questions WHERE id = ?", (a.question_id,)
    ).fetchone()
    if row is None:
        raise guards.Refusal(f"no question {a.question_id!r}")
    if row["channel"] != "audience":
        raise guards.Refusal("that question was typed on the Books, not spoken")
    if row["status"] != "open":
        raise guards.Refusal("that question is already answered")
    guards.clean(ctx, a.text, "answer", guards.ANSWER_CAP)
    guards.clean(ctx, a.spoken, "spoken", guards.SPOKEN_CAP)
    if not a.spoken.strip():
        raise guards.Refusal("spoken is empty")
    if checks.answer_problem(a.text) or checks.answer_problem(a.spoken):
        raise guards.Refusal(
            "talk to Don as 'you' and give the answer itself, not notes about him "
            "or what you plan to say"
        )
    if (checks.claims_write(a.text) or checks.claims_write(a.spoken)) and not _wrote(ctx):
        raise guards.Refusal(
            "you said it was noted, added or sent, but no tool did that this turn. "
            "Call the tool first (a reminder is calendar_add), or tell Don you can't yet"
        )
    with transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE questions SET answer = ?, spoken = ?, follow = ?, status = 'answered', "
            "answered_by = ?, answered_at = ? WHERE id = ?",
            (a.text, a.spoken.strip(), a.follow, ctx.actor, now_iso(), a.question_id),
        )
        ledger.write(ctx.conn, ctx.actor, "question_answered", detail={"id": a.question_id})
    return "answered"


def _wrote(ctx: UnderbossContext) -> bool:
    """Did a write tool succeed in this turn? Read from the ledger, since the turn started."""
    actions = [f"tool:{name}" for name in sorted(checks.WRITE_TOOLS)]
    marks = ",".join("?" * len(actions))
    row = ctx.conn.execute(
        f"SELECT 1 FROM ledger WHERE actor = ? AND action IN ({marks}) "
        "AND json_extract(detail, '$.status') = 'ok' AND id > COALESCE(("
        "SELECT MAX(id) FROM ledger WHERE action = 'audience_woken' "
        "AND json_extract(detail, '$.hit') = ?), 0) LIMIT 1",
        (ctx.actor, *actions, ctx.hit_id),
    ).fetchone()
    return row is not None


class Recall(BaseModel):
    query: str = Field(max_length=300)


MAX_GOOGLE_CALLS = 4


class MailSearch(BaseModel):
    query: str = Field(default="in:inbox", max_length=200)


class MailSend(BaseModel):
    to: str = Field(max_length=200)
    subject: str = Field(max_length=200)
    body: str = Field(max_length=2000)
    host: str = Field(default="", max_length=20)


class CalendarUpcoming(BaseModel):
    days: int = Field(default=7, ge=1, le=14)


class CalendarAdd(BaseModel):
    summary: str = Field(max_length=200)
    start: str = Field(max_length=40)
    end: str = Field(default="", max_length=40)
    host: str = Field(default="", max_length=20)


class ChatSend(BaseModel):
    space: str = Field(max_length=200)
    text: str = Field(max_length=2000)
    host: str = Field(default="", max_length=20)


class ChatRecent(BaseModel):
    pass


def _audience(ctx: UnderbossContext) -> None:
    row = ctx.conn.execute(
        "SELECT 1 FROM questions WHERE status = 'open' AND channel = 'audience' LIMIT 1"
    ).fetchone()
    if row is None:
        raise guards.Refusal("mail is only for a question Don just asked")
    if ctx.google_calls >= MAX_GOOGLE_CALLS:
        raise guards.Refusal("enough looking; call answer_audience with what you have")
    ctx.google_calls += 1


def _noted(
    ctx: UnderbossContext, kind: str, count: int, *, write: bool, host: str = "google"
) -> None:
    action = "jimmy_microsoft" if host == "microsoft" else "jimmy_google"
    with transaction(ctx.conn):
        ledger.write(
            ctx.conn,
            ctx.actor,
            f"{action}_write" if write else f"{action}_read",
            detail={"hit": ctx.hit_id, "kind": kind, "count": count},
        )


def _route(host: str, *, teams_id: str = "") -> str:
    name = host.strip().lower()
    if name in {"outlook", "microsoft", "teams"}:
        return "microsoft"
    if name in {"google", "gmail", "gchat", "gcal", ""}:
        if not name and teams_id and microsoft.teams_chat(teams_id):
            return "microsoft"
        return "google"
    return ""


def _beside(google_text: str, other_text: str, google_label: str, other_label: str) -> str:
    hide = "isn't connected" in google_text
    parts: list[str] = []
    if google_text and not hide:
        parts.extend(f"{google_label}: {line}" for line in google_text.splitlines())
    if other_text:
        parts.extend(f"{other_label}: {line}" for line in other_text.splitlines())
    return "\n".join(parts) if parts else google_text


def _show(ctx: UnderbossContext, lines: list[str], where: str) -> google.Shown:
    def check(line: str) -> str | None:
        return omerta_watch.check(ctx.conn, line, actor=ctx.actor, where=where)

    return google.render(lines, check)


def _read(ctx: UnderbossContext, kind: str, lines_fn: Callable[[], list[str]], where: str) -> str:
    try:
        lines = lines_fn()
    except google.GoogleError as exc:
        _noted(ctx, kind, 0, write=False)
        return str(exc)
    shown = _show(ctx, lines, where)
    _noted(ctx, kind, shown.count, write=False)
    return shown.text


def _read_microsoft(
    ctx: UnderbossContext, kind: str, lines_fn: Callable[[], list[str]], where: str
) -> str:
    try:
        lines = lines_fn()
    except microsoft.MicrosoftError as exc:
        _noted(ctx, kind, 0, write=False, host="microsoft")
        return str(exc)
    shown = _show(ctx, lines, where)
    _noted(ctx, kind, shown.count, write=False, host="microsoft")
    return shown.text


def mail_search(ctx: UnderbossContext, a: MailSearch) -> str:
    """Read Don's Gmail and, when connected, Outlook."""
    _audience(ctx)
    query = guards.clean(ctx, a.query.strip() or "in:inbox", "mail", 200)
    text = _read(ctx, "mail", lambda: google.mail_lines(google.read_mail(query)), "mail")
    if not microsoft.connected():
        return text
    outlook = _read_microsoft(
        ctx, "mail", lambda: microsoft.mail_lines(microsoft.read_mail(query)), "mail"
    )
    return _beside(text, outlook, "gmail", "outlook")


def mail_send(ctx: UnderbossContext, a: MailSend) -> str:
    """Send one email because Don asked. host is google or outlook."""
    _audience(ctx)
    to = guards.clean(ctx, a.to.strip(), "mail", 200)
    subject = guards.clean(ctx, a.subject.strip(), "mail", 200)
    body = guards.clean(ctx, a.body, "mail", 2000)
    host = _route(a.host)
    if host == "":
        _noted(ctx, "mail_send", 0, write=True)
        return "say google or outlook"
    if host == "microsoft":
        try:
            message_id = microsoft.send_mail(to, subject, body)
        except microsoft.MicrosoftError as exc:
            _noted(ctx, "mail_send", 0, write=True, host="microsoft")
            return str(exc)
        _noted(ctx, "mail_send", 1, write=True, host="microsoft")
        return "sent" if message_id == "sent" else f"sent {message_id}"
    try:
        message_id = google.send_mail(to, subject, body)
    except google.GoogleError as exc:
        _noted(ctx, "mail_send", 0, write=True)
        return str(exc)
    _noted(ctx, "mail_send", 1, write=True)
    return f"sent {message_id}"


def chat_recent(ctx: UnderbossContext, a: ChatRecent) -> str:
    """Read Don's recent Google Chat and, when connected, Teams chats."""
    _audience(ctx)
    text = _read(ctx, "chat", lambda: google.chat_lines(google.read_chat()), "chat")
    if not microsoft.connected():
        return text
    teams = _read_microsoft(
        ctx, "chat", lambda: microsoft.chat_lines(microsoft.read_chat()), "chat"
    )
    return _beside(text, teams, "gchat", "teams")


def chat_send(ctx: UnderbossContext, a: ChatSend) -> str:
    """Post one chat message because Don asked. space is a spaces/ id or a Teams chat id."""
    _audience(ctx)
    space = guards.clean(ctx, a.space.strip(), "chat", 200)
    text = guards.clean(ctx, a.text, "chat", 2000)
    host = _route(a.host, teams_id=space)
    if host == "":
        _noted(ctx, "chat_send", 0, write=True)
        return "say google or outlook"
    if host == "microsoft":
        try:
            name = microsoft.send_chat(space, text)
        except microsoft.MicrosoftError as exc:
            _noted(ctx, "chat_send", 0, write=True, host="microsoft")
            return str(exc)
        _noted(ctx, "chat_send", 1, write=True, host="microsoft")
        return f"sent {name}"
    try:
        name = google.send_chat(space, text)
    except google.GoogleError as exc:
        _noted(ctx, "chat_send", 0, write=True)
        return str(exc)
    _noted(ctx, "chat_send", 1, write=True)
    return f"sent {name}"


def calendar_upcoming(ctx: UnderbossContext, a: CalendarUpcoming) -> str:
    """Read Don's upcoming Google and, when connected, Outlook events."""
    _audience(ctx)
    text = _read(
        ctx,
        "calendar",
        lambda: google.calendar_lines(google.read_calendar(days=a.days)),
        "calendar",
    )
    if not microsoft.connected():
        return text
    outlook = _read_microsoft(
        ctx,
        "calendar",
        lambda: microsoft.calendar_lines(microsoft.read_calendar(days=a.days)),
        "calendar",
    )
    return _beside(text, outlook, "gcal", "outlook")


def calendar_add(ctx: UnderbossContext, a: CalendarAdd) -> str:
    """Put one event on Don's calendar because he asked. start is RFC3339."""
    _audience(ctx)
    summary = guards.clean(ctx, a.summary.strip(), "calendar", 200)
    start = guards.clean(ctx, a.start.strip(), "calendar", 40)
    end = guards.clean(ctx, a.end.strip(), "calendar", 40) if a.end.strip() else ""
    host = _route(a.host)
    if host == "":
        _noted(ctx, "calendar_add", 0, write=True)
        return "say google or outlook"
    if host == "microsoft":
        try:
            event_id = microsoft.add_event(summary, start, end)
        except microsoft.MicrosoftError as exc:
            _noted(ctx, "calendar_add", 0, write=True, host="microsoft")
            return str(exc)
        _noted(ctx, "calendar_add", 1, write=True, host="microsoft")
        return f"created {event_id}"
    try:
        event_id = google.add_event(summary, start, end)
    except google.GoogleError as exc:
        _noted(ctx, "calendar_add", 0, write=True)
        return str(exc)
    _noted(ctx, "calendar_add", 1, write=True)
    return f"created {event_id}"


def recall(ctx: UnderbossContext, a: Recall) -> str:
    """What Cognee kept about Don. It chooses what is worth remembering."""
    from borgata.audience.memory import recall as remembered

    return remembered(ctx.settings, a.query) or "nothing kept about that"


def audience_tools() -> dict[str, Tool]:
    """Family tools except `answer_don`, plus memory, Google, and `answer_audience`."""
    tools = {name: tool for name, tool in BY_NAME.items() if name != "answer_don"}
    tools.update(
        {
            "mail_search": Tool(
                "mail_search",
                "Read Don's mail. query is a Gmail search, default in:inbox. "
                "Outlook is included when it is connected. Lines say gmail or outlook.",
                MailSearch,
                mail_search,
            ),
            "mail_send": Tool(
                "mail_send",
                "Send one email. Only when Don asked. host is google or outlook; "
                "empty uses Google.",
                MailSend,
                mail_send,
            ),
            "chat_recent": Tool(
                "chat_recent",
                "Read Don's recent Google Chat and Teams chats. "
                "A line includes a spaces/ id or a Teams chat id.",
                ChatRecent,
                chat_recent,
            ),
            "chat_send": Tool(
                "chat_send",
                "Post one chat message. space is the spaces/ id or the Teams chat id. "
                "Only when Don asked.",
                ChatSend,
                chat_send,
            ),
            "calendar_upcoming": Tool(
                "calendar_upcoming",
                "Read Don's upcoming calendar events. Outlook is included when connected.",
                CalendarUpcoming,
                calendar_upcoming,
            ),
            "calendar_add": Tool(
                "calendar_add",
                "Add one calendar event or reminder. start is RFC3339 with an offset. "
                "end defaults to 30 minutes later. host is google or outlook; empty uses Google. "
                "Only when Don asked.",
                CalendarAdd,
                calendar_add,
            ),
            "recall": Tool(
                "recall",
                "What Jimmy's memory book kept about Don. Use it when the brief is not enough.",
                Recall,
                recall,
            ),
            "answer_audience": Tool(
                "answer_audience",
                "Answer out loud. follow is high (he will reply; wait), "
                "mid (ask if he needs anything else), or low (stop until he says Jimmy).",
                AnswerAudience,
                answer_audience,
            ),
        }
    )
    return tools
