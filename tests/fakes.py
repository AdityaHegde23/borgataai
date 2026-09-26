"""Test doubles: a scripted chat model, a recording front, and a registry that uses it."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from langchain_core.messages import AIMessage, BaseMessage

from borgata.plugins.protocols import PrState
from borgata.plugins.registry import BUILTINS, Registry


class Script:
    """Stands in for a tool-bound chat model: returns canned replies in order."""

    def __init__(self, *replies: AIMessage | Exception) -> None:
        self.replies = list(replies)
        self.seen: list[list[BaseMessage]] = []

    def invoke(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> AIMessage:
        self.seen.append(list(messages))
        if not self.replies:
            return call("end_tick", summary="script ran out")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


_counter = [0]


def call(name: str, **args: Any) -> AIMessage:
    """An AI message with one tool call."""
    _counter[0] += 1
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"tc-{_counter[0]}"}])


def calls(*named: tuple[str, dict[str, Any]]) -> AIMessage:
    out = []
    for name, args in named:
        _counter[0] += 1
        out.append({"name": name, "args": args, "id": f"tc-{_counter[0]}"})
    return AIMessage("", tool_calls=out)


class FakeFront:
    name = "github"
    opened: ClassVar[list[dict[str, str]]] = []
    state: ClassVar[PrState] = PrState("open")

    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        FakeFront.opened.append({"repo": str(repo), "branch": branch, "base": base, "title": title})
        return f"https://example.test/pr/{len(FakeFront.opened)}"

    def pr_state(self, pr_url: str) -> PrState:
        return FakeFront.state


def fake_registry() -> Registry:
    builtins = {k: dict(v) for k, v in BUILTINS.items()}
    builtins["fronts"]["github"] = "tests.fakes:FakeFront"
    return Registry(builtins=builtins)  # type: ignore[arg-type]


class FakeChannel:
    """A Wire channel that records instead of sending."""

    name = "imessage"
    sent: ClassVar[list[str]] = []
    works: ClassVar[bool] = True

    def __init__(self, *args: Any) -> None:
        pass

    def send(self, message: str, *, urgent: bool) -> bool:
        if FakeChannel.works:
            FakeChannel.sent.append(message)
        return FakeChannel.works


def wire_registry() -> Registry:
    """The fake front and a fake iMessage channel."""
    builtins = {k: dict(v) for k, v in BUILTINS.items()}
    builtins["fronts"]["github"] = "tests.fakes:FakeFront"
    builtins["wire_channels"] = {"imessage": "tests.fakes:FakeChannel"}
    return Registry(builtins=builtins)  # type: ignore[arg-type]
