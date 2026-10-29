"""Audience tools. Family tools stay bound to the Underboss dossier.

The notebook functions stay for the private store. The Audience turn does not
offer them: Cognee is the memory book, and `recall` reads it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from borgata.agentshell import Tool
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
    with transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE questions SET answer = ?, spoken = ?, follow = ?, status = 'answered', "
            "answered_by = ?, answered_at = ? WHERE id = ?",
            (a.text, a.spoken.strip(), a.follow, ctx.actor, now_iso(), a.question_id),
        )
        ledger.write(ctx.conn, ctx.actor, "question_answered", detail={"id": a.question_id})
    return "answered"


class Recall(BaseModel):
    query: str = Field(max_length=300)


def recall(ctx: UnderbossContext, a: Recall) -> str:
    """What Cognee kept about Don. It chooses what is worth remembering."""
    from borgata.audience.memory import recall as remembered

    return remembered(ctx.settings, a.query) or "nothing kept about that"


def audience_tools() -> dict[str, Tool]:
    """Family tools except `answer_don`, plus Cognee recall and `answer_audience`."""
    tools = {name: tool for name, tool in BY_NAME.items() if name != "answer_don"}
    tools.update(
        {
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
