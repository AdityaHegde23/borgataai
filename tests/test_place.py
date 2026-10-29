"""Where Don is, cached, and without the IP."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from borgata import place

NOW = datetime(2026, 10, 25, 18, tzinfo=UTC)


def test_a_lookup_is_cached_without_the_ip(tmp_path, monkeypatch) -> None:
    def fetch() -> place.Place | None:
        return place.Place("Seattle, Washington", 47.61, -122.33)

    monkeypatch.setattr(place, "_lookup", fetch)
    found = place.where(tmp_path, now=NOW)
    assert found is not None and found.label == "Seattle, Washington"
    saved = json.loads((tmp_path / "place.json").read_text())
    assert "ip" not in saved and saved["ok"] is True
    monkeypatch.setattr(place, "_lookup", lambda: None)
    again = place.where(tmp_path, now=NOW + timedelta(minutes=10))
    assert again is not None and again.label == "Seattle, Washington"
    assert "Seattle" in place.line(found) and "which city" in place.line(found)


def test_a_failed_lookup_is_not_asked_again_immediately(tmp_path, monkeypatch) -> None:
    calls = {"n": 0}

    def fetch() -> place.Place | None:
        calls["n"] += 1
        return None

    monkeypatch.setattr(place, "_lookup", fetch)
    assert place.where(tmp_path, now=NOW) is None
    assert place.where(tmp_path, now=NOW + timedelta(minutes=1)) is None
    assert calls["n"] == 1
