"""Keychain access for Anthropic API keys (D-047, D-049). Keys live only in the macOS
Keychain (service `borgata`): never in the database, config, logs or pages. The Books only
ever see whether a key exists and its last four characters."""

from __future__ import annotations

SERVICE = "borgata"
ANTHROPIC = "anthropic_api_key"  # the family's key


def racket_account(racket_id: str) -> str:
    """A racket's own key, used instead of the family's when set."""
    return f"{ANTHROPIC}:{racket_id}"


def get(account: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(SERVICE, account)
    except Exception:  # no keyring backend: treat as no key
        return None


def put(account: str, value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, account, value)


def delete(account: str) -> None:
    try:
        import keyring

        keyring.delete_password(SERVICE, account)
    except Exception:  # not there: nothing to delete
        return


def masked(account: str) -> str | None:
    """'••••abcd' for a saved key, None if there isn't one."""
    value = get(account)
    return f"••••{value[-4:]}" if value and len(value) > 8 else ("••••" if value else None)


def anthropic_key() -> str | None:
    return get(ANTHROPIC)


def has_anthropic_key() -> bool:
    return bool(anthropic_key())
