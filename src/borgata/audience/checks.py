"""Code checks on what Jimmy says, from the chat history (J-008).

Prompts already ask for all of this; the models still broke it, so it is code:

- LFM's front-of-house reply must not echo Don, carry a speaker label ("Don:"),
  or call Don "Jimmy". Any of those hands the question to Qwen.
- Live facts (weather, news, scores, prices) need tools LFM doesn't have, so they go
  to Qwen even when Don lets LFM answer everything.
- Qwen's answer must talk to Don, not narrate notes about him ("Don has a friend…").
- An answer may only say something was noted, added or sent if a write tool ran.
"""

from __future__ import annotations

import re

LIVE_FACTS = re.compile(
    r"\b(?:weather|forecast|rain\w*|temperature|news|headlines?|scores?|stocks?|"
    r"stock market|markets?|prices?|movies?|showtimes?|traffic|flights?)\b",
    re.IGNORECASE,
)
_LABEL = re.compile(r"^\s*(?:don|jimmy|user|assistant)\s*:", re.IGNORECASE)
_CALLS_DON_JIMMY = re.compile(r",\s*jimmy\s*[.!?]", re.IGNORECASE)  # "Bye, Jimmy."
_WORD = re.compile(r"[a-z0-9']+")
ECHO_OVERLAP = 0.7

_NARRATES = re.compile(
    r"^\s*don\s+(?:is|has|had|was|said|says|wants|wanted|asked|asks|added|needs|"
    r"reported|reports|confirmed|confirms|is (?:reporting|confirming|asking|explaining))\b",
    re.IGNORECASE,
)
_PLANS = re.compile(
    r"\bi(?:'ll| will| should)\s+(?:suggest|affirm|explain|respond|reply|answer|tell him)\b",
    re.IGNORECASE,
)
_TOPIC_FOR_DON = re.compile(r"^\s*[\w' -]{3,40} for Don\.", re.IGNORECASE)

_CLAIMS_WRITE = re.compile(
    r"\b(?:noted|i(?:'ve| have)\s+(?:added|saved|set|scheduled|booked|sent|logged|written|"
    r"put|made a note)|reminder(?: is)? set|i'll remind you|i'll keep it)\b",
    re.IGNORECASE,
)
WRITE_TOOLS = frozenset(
    {
        "update_notebook",
        "set_notebook_fact",
        "update_page",
        "set_fact",
        "send_order",
        "wake_consigliere",
        "pause_racket",
        "resume_racket",
        "boost_racket",
        "raise_family_sitdown",
        "calendar_add",
        "mail_send",
        "chat_send",
    }
)


def needs_live_facts(question: str) -> bool:
    return LIVE_FACTS.search(question) is not None


def front_reply_problem(question: str, reply: str) -> str | None:
    """Why LFM's reply can't be spoken, or None if it can."""
    if _LABEL.search(reply):
        return "label"
    if _CALLS_DON_JIMMY.search(reply):
        return "misnamed"
    if _echoes(question, reply):
        return "echo"
    return None


def answer_problem(text: str) -> str | None:
    """Why Qwen's answer reads as notes about Don rather than an answer to him."""
    first = text.strip().split("\n", 1)[0]
    if _NARRATES.search(first) or _TOPIC_FOR_DON.search(first):
        return "narrates"
    if _PLANS.search(text):
        return "plans"
    return None


def claims_write(text: str) -> bool:
    return _CLAIMS_WRITE.search(text) is not None


def _echoes(question: str, reply: str) -> bool:
    asked = _words(question)
    said = _words(reply)
    if len(said) < 2 or not asked:
        return False
    return len(said & asked) / len(said) >= ECHO_OVERLAP


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))
