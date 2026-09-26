"""Associates registry and per-hit MCP config generation (docs/PROJECT.md §3.6, §14)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import keyring
import keyring.errors
import pytest

from borgata.associates import mcp_config
from borgata.associates.mcp_config import generate, write_mcp_config
from borgata.associates.registry import Associate, AssociateError, load_associates
from tests.conftest import REPO_ROOT

REGISTRY = """
[associates.dev_db_readonly]
command = "uvx"
args = ["db-mcp", "--read-only"]
env = ["DB_URL"]
notes = "read-only dev db"

[associates.web_search]
command = "npx"
args = ["-y", "search-mcp"]
env = ["SEARCH_API_KEY"]
egress = true

[associates.plain]
command = "plain-mcp"
"""


@pytest.fixture
def registry(tmp_path: Path) -> dict[str, Associate]:
    path = tmp_path / "associates.toml"
    path.write_text(REGISTRY)
    return load_associates(path)


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    store = {
        ("borgata", "dev_db_readonly:DB_URL"): "postgres://ro@dev/db",
        ("borgata", "web_search:SEARCH_API_KEY"): "search-key",
    }
    monkeypatch.setattr(keyring, "get_password", lambda s, u: store.get((s, u)))
    return store


def test_shipped_registry_has_no_active_entries() -> None:
    assert load_associates(REPO_ROOT / "config" / "associates.toml") == {}


def test_missing_registry_means_no_associates(tmp_path: Path) -> None:
    assert load_associates(tmp_path / "nope.toml") == {}


def test_registry_loads_and_defaults(registry: dict[str, Associate]) -> None:
    assert set(registry) == {"dev_db_readonly", "web_search", "plain"}
    assert registry["web_search"].egress is True
    assert registry["dev_db_readonly"].egress is False
    assert registry["plain"].args == () and registry["plain"].env == ()


@pytest.mark.parametrize(
    "text",
    [
        '[associates.x]\ncommand = "a"\nsecret = "leak"\n',  # unknown key
        '[associates.x]\nargs = ["a"]\n',  # no command
        '[associates.Bad-Id]\ncommand = "a"\n',  # id shape
        '[associates.x]\ncommand = "a"\nenv = ["API_KEY=sk-123"]\n',  # a value, not a name
        '[associates.x]\ncommand = "a"\nenv = { API_KEY = "sk-123" }\n',  # values in config
        'x = 1\n[associates.y]\ncommand = "a"\n',  # unknown top-level key
        "[associates.x\n",  # broken TOML
    ],
)
def test_registry_rejects_bad_entries(tmp_path: Path, text: str) -> None:
    path = tmp_path / "associates.toml"
    path.write_text(text)
    with pytest.raises(AssociateError):
        load_associates(path)


def test_generate_exactly_the_enabled_associates(
    registry: dict[str, Associate], secrets: dict[tuple[str, str], str]
) -> None:
    config = generate(["dev_db_readonly", "plain"], registry, allow_egress=False)
    servers = config["mcpServers"]
    assert set(servers) == {"dev_db_readonly", "plain"}
    assert servers["dev_db_readonly"] == {
        "type": "stdio",
        "command": "uvx",
        "args": ["db-mcp", "--read-only"],
        "env": {"DB_URL": "postgres://ro@dev/db"},
    }
    assert "env" not in servers["plain"]


def test_generate_nothing_enabled_is_empty(registry: dict[str, Associate]) -> None:
    assert generate([], registry, allow_egress=True) == {"mcpServers": {}}


def test_generate_unknown_associate_is_an_error(registry: dict[str, Associate]) -> None:
    with pytest.raises(AssociateError, match="unknown associate 'nope'"):
        generate(["plain", "nope"], registry, allow_egress=True)


def test_egress_associate_needs_family_permission(
    registry: dict[str, Associate], secrets: dict[tuple[str, str], str]
) -> None:
    with pytest.raises(AssociateError, match="egress"):
        generate(["web_search"], registry, allow_egress=False)
    config = generate(["web_search"], registry, allow_egress=True)
    assert config["mcpServers"]["web_search"]["env"] == {"SEARCH_API_KEY": "search-key"}


def test_egress_associate_never_added_unless_enabled(
    registry: dict[str, Associate], secrets: dict[tuple[str, str], str]
) -> None:
    config = generate(["dev_db_readonly"], registry, allow_egress=True)
    assert "web_search" not in config["mcpServers"]


def test_missing_secret_is_an_error_naming_the_keychain_entry(
    registry: dict[str, Associate], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keyring, "get_password", lambda s, u: None)
    with pytest.raises(AssociateError, match="'dev_db_readonly:DB_URL'"):
        generate(["dev_db_readonly"], registry, allow_egress=False)


def test_keyring_failure_is_an_error(
    registry: dict[str, Associate], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(service: str, user: str) -> str | None:
        raise keyring.errors.NoKeyringError("no backend")

    monkeypatch.setattr(keyring, "get_password", broken)
    with pytest.raises(AssociateError, match="keychain lookup failed"):
        generate(["dev_db_readonly"], registry, allow_egress=False)


def test_injected_secret_lookup(registry: dict[str, Associate]) -> None:
    seen: list[tuple[str, str]] = []

    def lookup(service: str, user: str) -> str:
        seen.append((service, user))
        return "v"

    generate(["dev_db_readonly"], registry, allow_egress=False, get_secret=lookup)
    assert seen == [("borgata", mcp_config.keyring_user("dev_db_readonly", "DB_URL"))]


def test_write_mcp_config_is_0600(tmp_path: Path) -> None:
    path = tmp_path / "hits" / "h1" / "mcp.json"
    write_mcp_config(path, {"mcpServers": {"x": {"command": "a"}}})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"mcpServers": {"x": {"command": "a"}}}


def test_write_mcp_config_tightens_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text("old")
    path.chmod(0o644)
    write_mcp_config(path, {"mcpServers": {}})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"mcpServers": {}}
