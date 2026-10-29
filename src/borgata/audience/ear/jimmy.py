"""Whether an utterance is addressed to Jimmy.

Stock wake-word models don't know his name, and training one is a separate job.
Parakeet transcribes a short stretch of speech; this decides if it was for him.
"""

from __future__ import annotations

import re

# What Parakeet usually writes when it half-hears the name.
_NEAR = r"jimmie|jimy|jimmi|jimi|gimmy|jemmy|jimney|jimmyy"
_GREETING = r"(?:hey|hi|ok|okay|yo|um|uh)\s+"
# "jim" and "gym me" only count at the start. "Jimmy" and the near-misses count anywhere.
_LEADING = re.compile(
    rf"^(?:{_GREETING})*(?:{_NEAR}|jim(?:\s+me)?|gym(?:\s+me)?)\b[\s,.:;!\-]*",
    re.IGNORECASE,
)
_ANYWHERE = re.compile(rf"\b(?:jimmy|{_NEAR})\b", re.IGNORECASE)


def addresses_jimmy(text: str, name: str = "Jimmy") -> str | None:
    """The question, if `text` says his name. A leading "Hey Jimmy" is removed.

    The name anywhere else stays in the sentence ("tell Jimmy the build is red"),
    so the turn still sees what Don actually said. A near-miss ("Jimmie", "Jim")
    counts, because the recognizer often writes the name that way. None if the
    name isn't there.
    """
    cleaned = " ".join(text.split())
    if not cleaned or not _heard_name(cleaned, name):
        return None
    rest = _strip_leading(cleaned, name)
    return rest or cleaned


def _heard_name(cleaned: str, name: str) -> bool:
    if re.search(rf"\b{re.escape(name)}\b", cleaned, re.IGNORECASE):
        return True
    if _ANYWHERE.search(cleaned):
        return True
    return _LEADING.match(cleaned) is not None


def drop_name(text: str, name: str = "Jimmy") -> str:
    """Take one leading "Hey Jimmy" off. In a follow-up the name is not the question."""
    cleaned = " ".join(text.split())
    rest = _strip_leading(cleaned, name)
    return rest or cleaned


_AS_JIMMY = re.compile(r"^(?:hey\s+)?jimmy\s*:\s*", re.IGNORECASE)
_CALLED_JIMMY = re.compile(r",\s*jimmy\b", re.IGNORECASE)


def to_don(text: str) -> str:
    """He is Don. Drop a "Jimmy:" label and a ", Jimmy" he was called by."""
    words = _AS_JIMMY.sub("", " ".join(text.split()))
    words = _CALLED_JIMMY.sub("", words)
    return re.sub(r"\s+([.!?])", r"\1", " ".join(words.split()))


def wake_only(text: str, name: str = "Jimmy") -> bool:
    """True when he was named and nothing was asked yet. That opens the mic."""
    cleaned = " ".join(text.split())
    if not cleaned or addresses_jimmy(text, name) is None:
        return False
    return _strip_leading(cleaned, name) == ""


def _strip_leading(cleaned: str, name: str) -> str:
    rest = _LEADING.sub("", cleaned, count=1).strip()
    if rest != cleaned:
        return rest
    return re.sub(
        rf"^(?:{_GREETING})*{re.escape(name)}\b[\s,.:;!\-]*",
        "",
        cleaned,
        count=1,
        flags=re.IGNORECASE,
    ).strip()
