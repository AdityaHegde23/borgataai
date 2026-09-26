"""Request guards for a local-only app (§13, §14).

- Every request must name a loopback host (blocks DNS-rebinding pages from reading the Books).
- Every state-changing request must come from the Books' own pages: its Origin (or, when a
  browser sends none, its Referer) must match the Host it was sent to. This stops another
  site open in Don's browser from posting forms to 127.0.0.1.
"""

from __future__ import annotations

from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def host_is_local(host: str | None) -> bool:
    if not host:
        return False
    return urlsplit(f"//{host}").hostname in LOCAL_HOSTS


def same_origin(host: str | None, origin: str | None, referer: str | None) -> bool:
    """True if Origin (preferred) or Referer points at `host` (host[:port])."""
    if not host:
        return False
    source = origin if origin and origin != "null" else referer
    if not source:
        return False
    parts = urlsplit(source)
    return parts.scheme in ("http", "https") and parts.netloc == host


def refusal(method: str, headers: dict[str, str]) -> str | None:
    """Why this request is refused, or None if it may proceed."""
    host = headers.get("host")
    if not host_is_local(host):
        return "the Books only answer on 127.0.0.1"
    if method.upper() in SAFE_METHODS:
        return None
    if not same_origin(host, headers.get("origin"), headers.get("referer")):
        return "cross-site request refused"
    return None
