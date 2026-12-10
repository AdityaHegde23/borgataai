"""The Underboss agent's tools (§8.9). They see the family through the Books' state and
kick-ups only, and act downward through ledgered orders."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from borgata import omerta_watch, websearch
from borgata.agentshell import Tool
from borgata.clock import now_iso
from borgata.db import family, ledger, whispers
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.underboss.agent import guards
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.morning_word import MORNING_KEY
from borgata.underboss.engine import control

MAX_WEB_LOOKUPS = 4


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, indent=1, default=str)


QUIET = "Don paused this racket: don't mention it, ask about it or act on it until he resumes it"


class NoArgs(BaseModel):
    pass


def roll_call(ctx: UnderbossContext, a: NoArgs) -> str:
    """Rackets with status, flags and counts — no job descriptions, no racket context."""
    out: list[dict[str, Any]] = []
    for r in rackets_repo.list_all(ctx.conn):
        if r.status == "paused":  # D-033: no counts, nothing to talk about
            out.append({"racket": r.id, "name": r.name, "status": "paused", "note": QUIET})
            continue
        counts = {
            row[0]: row[1]
            for row in ctx.conn.execute(
                "SELECT status, COUNT(*) FROM jobs WHERE racket_id = ? GROUP BY status", (r.id,)
            )
        }
        running = ctx.conn.execute(
            "SELECT COUNT(*) FROM hits WHERE racket_id = ? AND status = 'running'", (r.id,)
        ).fetchone()[0]
        sitdowns = ctx.conn.execute(
            "SELECT COUNT(*) FROM sitdowns WHERE racket_id = ? AND status = 'open'", (r.id,)
        ).fetchone()[0]
        out.append(
            {
                "racket": r.id,
                "name": r.name,
                "priority": r.priority,
                "status": r.status,
                "blessed": r.blessed,
                "crew": r.crew,
                "deadline": r.deadline,
                "jobs": counts,
                "running_hits": running,
                "open_sitdowns": sitdowns,
            }
        )
    bank_state = family.get(ctx.conn, "bank") or "open"
    return _text({"rackets": out, "bank": bank_state, "lying_low": family.lying_low(ctx.conn)})


class ReadKickups(BaseModel):
    racket_id: str | None = None
    since_hours: float = Field(24, gt=0, le=24 * 14)
    kind: Literal["progress", "blocked", "sitdown_required", "done", "risk", "daily"] | None = None


def read_kickups(ctx: UnderbossContext, a: ReadKickups) -> str:
    since = (datetime.now(UTC) - timedelta(hours=a.since_hours)).isoformat().replace("+00:00", "Z")
    sql = (
        "SELECT racket_id, kind, urgency, summary, created_at FROM kickups WHERE created_at >= ? "
        "AND racket_id NOT IN (SELECT id FROM rackets WHERE status = 'paused')"
    )
    args: list[Any] = [since]
    if a.racket_id:
        sql += " AND racket_id = ?"
        args.append(a.racket_id)
    if a.kind:
        sql += " AND kind = ?"
        args.append(a.kind)
    rows = ctx.conn.execute(sql + " ORDER BY created_at DESC LIMIT 100", args).fetchall()
    return _text([dict(r) for r in rows] or "no kick-ups")


class Query(BaseModel):
    query: str = Field(max_length=300)


class Page(BaseModel):
    page: str


class UpdatePage(BaseModel):
    page: str
    content: str
    sources: list[str] = Field(min_length=1)
    kind: str
    summary: str = Field(max_length=200)


class Fact(BaseModel):
    key: str


class SetFact(BaseModel):
    key: str
    value: Any


def search_dossier(ctx: UnderbossContext, a: Query) -> str:
    return _text(
        [
            {"page": h.page, "summary": h.summary, "snippet": h.snippet}
            for h in ctx.dossier.search(a.query)
        ]
        or "no matching pages"
    )


def read_page(ctx: UnderbossContext, a: Page) -> str:
    return ctx.dossier.read_page(a.page).text


def update_page(ctx: UnderbossContext, a: UpdatePage) -> str:
    r = ctx.dossier.update_page(a.page, a.content, a.sources, kind=a.kind, summary=a.summary)
    return f"{'created' if r.created else 'updated'} {r.page}"


def read_fact(ctx: UnderbossContext, a: Fact) -> str:
    value = ctx.dossier.read_fact(a.key)
    return _text(value if value is not None else "no such fact")


def set_fact(ctx: UnderbossContext, a: SetFact) -> str:
    ctx.dossier.set_fact(a.key, a.value)
    return f"fact {a.key} set"


class SendOrder(BaseModel):
    racket_id: str
    text: str = Field(max_length=guards.ORDER_CAP)
    urgency: Literal["low", "normal", "high"] = "normal"


def send_order(ctx: UnderbossContext, a: SendOrder) -> str:
    """An order for one Consigliere, shown in its next muster (and it wakes up)."""
    r = guards.racket(ctx, a.racket_id)
    guards.clean(ctx, a.text, "order", guards.ORDER_CAP)
    key = f"orders:{r.id}"
    with transaction(ctx.conn):
        orders = family.get_json(ctx.conn, key) or []
        orders.append({"text": a.text, "urgency": a.urgency, "at": now_iso()})
        family.put_json(ctx.conn, key, orders[-10:])
        whispers.add(ctx.conn, "order", racket_id=r.id, payload={"urgency": a.urgency})
        ledger.write(
            ctx.conn,
            ctx.actor,
            "order_sent",
            racket_id=r.id,
            detail={"urgency": a.urgency, "chars": len(a.text)},
        )
    return f"order sent to {r.id}"


class RacketArg(BaseModel):
    racket_id: str


def wake_consigliere(ctx: UnderbossContext, a: RacketArg) -> str:
    r = guards.racket(ctx, a.racket_id)
    with transaction(ctx.conn):
        family.put(ctx.conn, f"consigliere_wake:{r.id}", now_iso())
        ledger.write(ctx.conn, ctx.actor, "consigliere_wake_requested", racket_id=r.id)
    return f"{r.id} will tick next"


class PauseArgs(BaseModel):
    racket_id: str
    reason: str = Field(max_length=300)


def pause_racket(ctx: UnderbossContext, a: PauseArgs) -> str:
    r = guards.racket(ctx, a.racket_id)
    guards.clean(ctx, a.reason, "reason", 300)
    if r.status != "active" or not control.set_paused(ctx.conn, r.id, True, actor=ctx.actor):
        raise guards.Refusal(f"{r.id} is {r.status}; only active rackets can be paused")
    return f"paused {r.id}"


def resume_racket(ctx: UnderbossContext, a: PauseArgs) -> str:
    r = guards.racket(ctx, a.racket_id, paused_ok=True)
    guards.not_dons_pause(ctx, r.id)
    if r.status != "paused" or not control.set_paused(ctx.conn, r.id, False, actor=ctx.actor):
        raise guards.Refusal(f"{r.id} is {r.status}, not paused")
    return f"resumed {r.id}"


class BoostArgs(BaseModel):
    racket_id: str
    hours: float = Field(gt=0, le=guards.MAX_BOOST_H)


def boost_racket(ctx: UnderbossContext, a: BoostArgs) -> str:
    """Temporary queue boost; Don's priority flags stay untouched."""
    r = guards.racket(ctx, a.racket_id)
    until = (datetime.now(UTC) + timedelta(hours=a.hours)).isoformat().replace("+00:00", "Z")
    with transaction(ctx.conn):
        family.put(ctx.conn, f"boost:{r.id}", until)
        ledger.write(
            ctx.conn, ctx.actor, "racket_boosted", racket_id=r.id, detail={"hours": a.hours}
        )
    return f"{r.id} boosted until {until}"


class FamilySitdown(BaseModel):
    question: str = Field(max_length=guards.QUESTION_CAP)
    racket_id: str | None = None  # the racket it is about, if any
    options: list[str] = Field(default_factory=list, max_length=6)
    urgency: Literal["low", "normal", "high"] = "normal"


def raise_family_sitdown(ctx: UnderbossContext, a: FamilySitdown) -> str:
    racket_id = guards.racket(ctx, a.racket_id).id if a.racket_id else None
    guards.clean(ctx, a.question + "\n" + "\n".join(a.options), "sit-down", guards.QUESTION_CAP * 2)
    sitdown_id = "fs-" + uuid.uuid4().hex[:10]
    with transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO family_sitdowns (id, question, options, urgency, created_at, racket_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (sitdown_id, a.question, json.dumps(a.options), a.urgency, now_iso(), racket_id),
        )
        ledger.write(ctx.conn, ctx.actor, "family_sitdown_raised", detail={"id": sitdown_id})
    return f"asked Don ({sitdown_id}); his answer arrives in a later tick"


class Text(BaseModel):
    text: str


def write_morning_word(ctx: UnderbossContext, a: Text) -> str:
    guards.clean(ctx, a.text, "Morning Word", guards.MORNING_WORD_CAP)
    with transaction(ctx.conn):
        family.put_json(ctx.conn, MORNING_KEY, {"text": a.text, "at": now_iso(), "by": "agent"})
        ledger.write(ctx.conn, ctx.actor, "morning_word_written")
    return "Morning Word published"


class WordP1(BaseModel):
    dedupe_key: str
    text: str = Field(max_length=guards.P1_TEXT_CAP)


def word_p1(ctx: UnderbossContext, a: WordP1) -> str:
    """Fill the text of a P1 the engine already fired. Can't create, suppress or delay one."""
    if family.get(ctx.conn, f"p1_pending:{a.dedupe_key}") is None:
        raise guards.Refusal("no P1 is waiting for words under that key")
    guards.clean(ctx, a.text, "P1 text", guards.P1_TEXT_CAP)
    with transaction(ctx.conn):
        family.put(ctx.conn, f"p1_text:{a.dedupe_key}", a.text)
        ledger.write(ctx.conn, ctx.actor, "p1_worded", detail={"key": a.dedupe_key})
    return "worded; the engine sends it"


class AnswerDon(BaseModel):
    question_id: str
    text: str = Field(max_length=guards.ANSWER_CAP)


def answer_don(ctx: UnderbossContext, a: AnswerDon) -> str:
    """Answer one of Don's questions from the Books. Only what you can see: kick-ups, the
    Books' state and your dossier — never racket internals."""
    row = ctx.conn.execute(
        "SELECT status, channel FROM questions WHERE id = ?", (a.question_id,)
    ).fetchone()
    if row is None:
        raise guards.Refusal(f"no question {a.question_id!r}")
    if row["channel"] == "audience":
        raise guards.Refusal("that question is an Audience; Jimmy answers it out loud")
    if row["status"] != "open":
        raise guards.Refusal("that question is already answered")
    guards.clean(ctx, a.text, "answer", guards.ANSWER_CAP)
    with transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE questions SET answer = ?, status = 'answered', answered_by = ?, "
            "answered_at = ? WHERE id = ?",
            (a.text, ctx.actor, now_iso(), a.question_id),
        )
        ledger.write(ctx.conn, ctx.actor, "question_answered", detail={"id": a.question_id})
    return "answered"


class WebQuery(BaseModel):
    query: str = Field(max_length=300)


class WebPage(BaseModel):
    url: str = Field(max_length=2000)


def _don_is_waiting(ctx: UnderbossContext) -> None:
    """A scheduled tick must not send a query off the machine on its own."""
    row = ctx.conn.execute(
        "SELECT 1 FROM questions WHERE status = 'open' AND channel IN ('books', 'audience') LIMIT 1"
    ).fetchone()
    if row is None:
        raise guards.Refusal("web search is only for a question Don just asked")
    if ctx.web_lookups >= MAX_WEB_LOOKUPS:
        raise guards.Refusal("enough looking; call answer_audience with what you have")


def web_search(ctx: UnderbossContext, a: WebQuery) -> str:
    """Look up the live world. The model calls this only when the family cannot answer."""
    _don_is_waiting(ctx)
    query = guards.clean(ctx, a.query.strip(), "search", 300)
    if not query:
        raise guards.Refusal("the search is empty")
    # A failed search still counts. Otherwise the model retries until the step budget dies.
    ctx.web_lookups += 1
    try:
        hits = websearch.search(query)
    except websearch.WebSearchError as exc:
        _searched(ctx, query, 0)
        return str(exc)
    kept = []
    for hit in hits:
        if omerta_watch.check(ctx.conn, hit["snippet"], actor=ctx.actor, where="web"):
            continue
        kept.append(hit)
    _searched(ctx, query, len(kept))
    return _text(kept or "no results")


def web_read(ctx: UnderbossContext, a: WebPage) -> str:
    """Read one public page when the snippets were not enough to answer Don."""
    _don_is_waiting(ctx)
    ctx.web_lookups += 1
    try:
        text = websearch.read_url(a.url.strip())
    except websearch.WebSearchError as exc:
        _read(ctx, a.url)
        return str(exc)
    guards.clean(ctx, text, "page", websearch.READ_CAP)
    _read(ctx, a.url)
    return text


def _searched(ctx: UnderbossContext, query: str, results: int) -> None:
    with transaction(ctx.conn):
        ledger.write(
            ctx.conn,
            ctx.actor,
            "web_searched",
            detail={"hit": ctx.hit_id, "query": query[:300], "results": results},
        )


def _read(ctx: UnderbossContext, url: str) -> None:
    with transaction(ctx.conn):
        ledger.write(ctx.conn, ctx.actor, "web_read", detail={"hit": ctx.hit_id, "url": url[:300]})


class EndTick(BaseModel):
    summary: str = Field(max_length=500)


def end_tick(ctx: UnderbossContext, a: EndTick) -> str:
    return "tick ended"


ALL = [
    Tool("roll_call", "Rackets, flags, job counts, running hits, Bank.", NoArgs, roll_call),
    Tool("read_kickups", "Kick-ups from the Consiglieres.", ReadKickups, read_kickups),
    Tool("search_dossier", "Search your own dossier.", Query, search_dossier),
    Tool("read_page", "Read a page of your dossier.", Page, read_page),
    Tool("update_page", "Write a page of your dossier (cite sources).", UpdatePage, update_page),
    Tool("read_fact", "Read a fact from your dossier.", Fact, read_fact),
    Tool("set_fact", "Record a fact in your dossier.", SetFact, set_fact),
    Tool("send_order", "Give one Consigliere an order (short, concrete).", SendOrder, send_order),
    Tool("wake_consigliere", "Make a racket's Consigliere tick now.", RacketArg, wake_consigliere),
    Tool("pause_racket", "Stop new work for one racket, with the reason.", PauseArgs, pause_racket),
    Tool("resume_racket", "Restart a racket you paused.", PauseArgs, resume_racket),
    Tool("boost_racket", "Move a racket up the queue for a few hours.", BoostArgs, boost_racket),
    Tool(
        "raise_family_sitdown",
        "Ask Don a family-level question.",
        FamilySitdown,
        raise_family_sitdown,
    ),
    Tool("write_morning_word", "Publish today's Morning Word.", Text, write_morning_word),
    Tool("word_p1", "Word a P1 the engine is about to send.", WordP1, word_p1),
    Tool("answer_don", "Answer one of Don's questions from the Books.", AnswerDon, answer_don),
    Tool(
        "web_search",
        "Search the live web. Use it only when Don asked and the answer depends on "
        "the world right now (weather, news, scores, prices), not on the family or the notebook.",
        WebQuery,
        web_search,
    ),
    Tool(
        "web_read",
        "Read one https page from a web_search result, when the snippets were not enough.",
        WebPage,
        web_read,
    ),
    Tool("end_tick", "Finish this tick.", EndTick, end_tick),
]
BY_NAME = {t.name: t for t in ALL}
