"""Front of house: LFM may answer small talk; everything else goes to Qwen.

The rule that sends a question to Qwen is code, not the prompt. LFM has no
tools but `ask_jimmy`, so it can only talk: it cannot read the family or act.
Its answer is still scanned and ledgered like any other.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from borgata.audience import checks

# Topics, not question words: "who are you" is small talk, "who did I meet" is memory.
# Work, memory, people in Don's life, the outside world, and time go to Qwen, which has the
# tools and the memory for them.
_QWEN = re.compile(
    r"\b(?:rackets?|jobs?|hits?|capos?|consigliere|underboss|borgata|family|"
    r"prs?|pull requests?|branch(?:es)?|builds?|deploy\w*|merge\w*|reviews?|sit-?downs?|"
    r"kick-?ups?|tests?|bugs?|code|repo\w*|status|blocked|stuck|waiting|running|"
    r"progress|plan\w*|priorit\w*|work\w*|projects?|tasks?|tickets?|issues?|"
    r"remember\w*|remind\w*|memory|forg[eo]t\w*|notes?|yesterday|last (?:week|night|time)|"
    r"today|tonight|tomorrow|this (?:morning|evening|week)|schedule|calendar|meeting\w*|"
    r"what time|the time|dates?|what day|which day|"
    r"i (?:said|told|asked|talked|spoke|met|called)|did i|have i|my (?:wife|boss|team|mom|dad|"
    r"friend\w*|brother|sister|kids?)|"
    r"weather|news|scores?|search|look (?:it )?up|google|price\w*|near me|movies?|"
    r"emails?|mails?|gmail|outlook|inbox|g-?chat|messages?|texts?|whatsapp|slack|teams|"
    r"how (?:much|many|long))\b",
    re.IGNORECASE,
)
MAX_CHARS = 240


@dataclass(frozen=True)
class FrontReply:
    kind: Literal["answer", "escalate"]
    text: str
    ms: float
    reason: str


def must_go_to_qwen(question: str) -> bool:
    return len(question) > MAX_CHARS or _QWEN.search(question) is not None


def decide(
    question: str, ask: Callable[[str], tuple[str, str]], *, cap: int, rule: bool = True
) -> FrontReply:
    """Ask LFM only when the rule allows it. Any doubt goes to Qwen.

    `rule=False` is Don's "LFM answers everything": LFM still hands off when it calls
    ask_jimmy, fails, runs long, or the reply fails `checks` (an echo, a "Don:" label,
    calling Don Jimmy), and live facts (weather, news, scores) always go to Qwen.
    """
    if rule and must_go_to_qwen(question):
        return FrontReply("escalate", question, 0.0, "rule")
    if checks.needs_live_facts(question):  # LFM has no tools: it could only make them up
        return FrontReply("escalate", question, 0.0, "live")
    started = time.perf_counter()
    try:
        kind, text = ask(question)
    except Exception:
        return FrontReply("escalate", question, _since(started), "error")
    ms = _since(started)
    words = " ".join(text.split())
    if kind != "answer" or not words or len(words) > cap:
        return FrontReply("escalate", question, ms, "model")
    problem = checks.front_reply_problem(question, words)
    if problem:
        return FrontReply("escalate", question, ms, problem)
    return FrontReply("answer", words, ms, "model")


def _since(started: float) -> float:
    return (time.perf_counter() - started) * 1000
