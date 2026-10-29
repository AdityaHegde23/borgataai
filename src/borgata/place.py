"""Where Don is, for weather and near-me questions.

The city comes from a public IP lookup (the same kind of egress as web search).
The IP itself is not stored. A cached answer is reused for half an hour.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

_FRESH = timedelta(minutes=30)
_RETRY = timedelta(minutes=5)
_URL = "https://ipwho.is/"


@dataclass(frozen=True)
class Place:
    label: str
    latitude: float
    longitude: float


def where(data_dir: Path, *, now: datetime | None = None) -> Place | None:
    """The cached place, or a fresh lookup. None when the lookup doesn't answer."""
    now = now or datetime.now(UTC)
    path = data_dir / "place.json"
    cached = _read(path, now)
    if cached is not None or _negative(path, now):
        return cached
    place = _lookup()
    _write(path, place, now)
    return place


def line(place: Place) -> str:
    """One sentence for the Audience brief. The model should not ask which city."""
    return (
        f"Don is in {place.label} ({place.latitude:.2f}, {place.longitude:.2f}). "
        "For the weather and anything near him, put this place in the search. "
        "Do not ask which city."
    )


def _lookup() -> Place | None:
    try:
        out = subprocess.run(
            ["curl", "-fsS", "--max-time", "4", _URL],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    try:
        body = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(body, dict) or body.get("success") is False:
        return None
    city = str(body.get("city") or "").strip()
    region = str(body.get("region") or "").strip()
    try:
        lat = float(body["latitude"])
        lon = float(body["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    label = ", ".join(part for part in (city, region) if part)
    if not label:
        return None
    return Place(label, lat, lon)


def _read(path: Path, now: datetime) -> Place | None:
    raw = _load(path)
    if raw is None or not raw.get("ok"):
        return None
    if now - _at(raw) > _FRESH:
        return None
    label = raw.get("label")
    lat = raw.get("latitude")
    lon = raw.get("longitude")
    if not isinstance(label, str) or not isinstance(lat, int | float) or isinstance(lat, bool):
        return None
    if not isinstance(lon, int | float) or isinstance(lon, bool):
        return None
    return Place(label, float(lat), float(lon))


def _negative(path: Path, now: datetime) -> bool:
    raw = _load(path)
    return raw is not None and not raw.get("ok") and now - _at(raw) <= _RETRY


def _load(path: Path) -> dict[str, object] | None:
    try:
        body = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _at(raw: dict[str, object]) -> datetime:
    try:
        heard = datetime.fromisoformat(str(raw.get("at") or ""))
    except ValueError:
        return datetime.fromtimestamp(0, UTC)
    if heard.tzinfo is None:
        heard = heard.replace(tzinfo=UTC)
    return heard


def _write(path: Path, place: Place | None, now: datetime) -> None:
    if place is None:
        body: dict[str, object] = {"ok": False, "at": now.isoformat()}
    else:
        body = {
            "ok": True,
            "at": now.isoformat(),
            "label": place.label,
            "latitude": place.latitude,
            "longitude": place.longitude,
        }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body))
    except OSError:
        return
