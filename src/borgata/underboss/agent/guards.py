"""Underboss agent guards (§8.9), enforced in code inside the tools."""

from __future__ import annotations

from borgata import omerta_watch
from borgata.agentshell import Refusal
from borgata.db import rackets as rackets_repo
from borgata.models import Racket
from borgata.underboss.agent.context import UnderbossContext

ORDER_CAP = 500
MORNING_WORD_CAP = 4000
P1_TEXT_CAP = 300
QUESTION_CAP = 1000
ANSWER_CAP = 3000
SPOKEN_CAP = 1600  # a short reply, or a song or story he was asked to say
MAX_BOOST_H = 24


def racket(ctx: UnderbossContext, racket_id: str, *, paused_ok: bool = False) -> Racket:
    """A live racket. Paused ones are off limits (D-033) unless the tool is resume itself."""
    r = rackets_repo.get(ctx.conn, racket_id)
    if r is None or r.status == "archived":
        raise Refusal(f"no racket {racket_id!r}")
    if r.status == "paused" and not paused_ok:
        raise Refusal(f"{r.id} is paused: leave it alone until it is resumed")
    return r


def clean(ctx: UnderbossContext, text: str, what: str, cap: int) -> str:
    if len(text) > cap:
        raise Refusal(f"{what} is too long ({len(text)} chars, cap {cap})")
    problem = omerta_watch.check(ctx.conn, text, actor=ctx.actor, where=what)
    if problem:
        raise Refusal(f"{what} refused: {problem}")
    return text


def not_dons_pause(ctx: UnderbossContext, racket_id: str) -> None:
    """Don can override the Underboss, not the other way round."""
    row = ctx.conn.execute(
        "SELECT actor FROM ledger WHERE racket_id = ? AND action = 'racket_paused' "
        "ORDER BY id DESC LIMIT 1",
        (racket_id,),
    ).fetchone()
    if row and row["actor"] == "don":
        raise Refusal("Don paused this racket; only he resumes it")
