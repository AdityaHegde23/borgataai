"""Keychain lookups that several parts need (D-047). Only whether a key exists ever leaves
this module's callers; the value goes straight to the client that uses it."""

from __future__ import annotations

SERVICE = "borgata"
ANTHROPIC = "anthropic_api_key"


def anthropic_key() -> str | None:
    try:
        import keyring

        return keyring.get_password(SERVICE, ANTHROPIC)
    except Exception:  # no keyring backend: treat as no key
        return None


def has_anthropic_key() -> bool:
    return bool(anthropic_key())
