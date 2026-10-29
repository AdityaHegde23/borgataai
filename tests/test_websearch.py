"""Jimmy searches the live web only when Don asked, on either crew."""

from __future__ import annotations

import pytest

from borgata.agentshell import Budget, Refusal
from borgata.audience.turn.tools import audience_tools
from borgata.consigliere.tools import BY_NAME as CONSIGLIERE
from borgata.underboss.agent.context import UnderbossContext
from borgata.underboss.agent.tools import BY_NAME, WebPage, WebQuery, web_read, web_search
from borgata.websearch import WebSearchError, require_public_https, search
from tests.conftest import Family
from tests.fakes import wire_registry
from tests.vetting_fixtures import FAKE_KEY


def _ctx(family: Family) -> UnderbossContext:
    return UnderbossContext(
        family.db, family.settings, wire_registry(), "h-web", Budget(5, 1000, 60)
    )


def _ask(family: Family, channel: str = "books") -> None:
    family.db.execute(
        "INSERT INTO questions (id, question, channel, created_at) VALUES (?, ?, ?, ?)",
        ("q-weather", "what's the weather", channel, "2026-10-25T17:00:00Z"),
    )


def test_both_crews_share_the_tool_and_a_capo_does_not() -> None:
    assert "web_search" in BY_NAME and "web_search" in audience_tools()
    assert "web_search" not in CONSIGLIERE


def test_a_family_tick_cannot_search(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "borgata.websearch.search", lambda *a, **k: (_ for _ in ()).throw(AssertionError("left"))
    )
    with pytest.raises(Refusal, match="only for a question"):
        web_search(_ctx(family), WebQuery(query="weather today"))


def test_search_asks_google_first(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("ddgs")
    seen: dict[str, object] = {}

    class _DDGS:
        def __init__(self, timeout: int | None = None, verify: bool = True) -> None:
            seen["verify"] = verify

        def text(
            self, query: str, max_results: int = 5, backend: str = "auto"
        ) -> list[dict[str, str]]:
            seen["backend"] = backend
            if backend != "google":
                return []
            return [{"title": "NFL", "href": "https://www.nfl.com/scores", "body": "Chiefs 24"}]

        def close(self) -> None:
            return None

    monkeypatch.setattr("ddgs.DDGS", _DDGS)
    hits = search("NFL scores today")
    assert seen["verify"] is False and seen["backend"] == "google"
    assert hits[0]["url"] == "https://www.nfl.com/scores" and "24" in hits[0]["snippet"]


def test_the_model_can_look_up_the_weather(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(
        "borgata.websearch.search",
        lambda query, limit=5: [
            {"title": "Weather", "url": "https://example.com/w", "snippet": "62°F and cloudy"}
        ],
    )
    text = web_search(_ctx(family), WebQuery(query="weather today"))
    assert "62" in text and "cloudy" in text
    assert family.db.execute("SELECT 1 FROM ledger WHERE action = 'web_searched'").fetchone()


def test_a_secret_query_does_not_leave(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family, "audience")
    monkeypatch.setattr(
        "borgata.websearch.search", lambda *a, **k: (_ for _ in ()).throw(AssertionError("left"))
    )
    with pytest.raises(Refusal):
        web_search(_ctx(family), WebQuery(query=f"aws_access_key_id = {FAKE_KEY}"))


def test_a_failed_search_counts(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)

    def boom(query: str, limit: int = 5) -> list[dict[str, str]]:
        raise WebSearchError("the search failed")

    monkeypatch.setattr("borgata.websearch.search", boom)
    ctx = _ctx(family)
    for _ in range(4):
        assert "failed" in web_search(ctx, WebQuery(query="weather today"))
    with pytest.raises(Refusal, match="enough looking"):
        web_search(ctx, WebQuery(query="weather tomorrow"))


def test_four_lookups_then_stop(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr("borgata.websearch.search", lambda query, limit=5: [])
    ctx = _ctx(family)
    for _ in range(4):
        web_search(ctx, WebQuery(query="weather today"))
    with pytest.raises(Refusal, match="enough looking"):
        web_search(ctx, WebQuery(query="weather tomorrow"))


def test_a_private_page_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def local(*_a, **_k):  # type: ignore[no-untyped-def]
        return [(2, 1, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr("borgata.websearch.socket.getaddrinfo", local)
    with pytest.raises(WebSearchError, match="stays on this machine"):
        require_public_https("https://home.example/")
    with pytest.raises(WebSearchError, match="public https"):
        require_public_https("http://weather.example/")


def test_reading_is_the_text_only(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(family)
    monkeypatch.setattr(
        "borgata.websearch.read_url",
        lambda url, limit=4000: "Partly cloudy, high of 64.",
    )
    assert "64" in web_read(_ctx(family), WebPage(url="https://example.com/w"))
