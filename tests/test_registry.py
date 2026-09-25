from __future__ import annotations

from importlib.metadata import EntryPoint

import pytest

from borgata.plugins import registry as registry_mod
from borgata.plugins.protocols import Front, Trade
from borgata.plugins.registry import BUILTINS, PluginError, Registry, get_registry


def test_generic_trade_is_built_in_and_satisfies_protocol() -> None:
    reg = get_registry()
    assert reg.has("trades", "generic")
    trade = reg.get("trades", "generic")
    assert isinstance(trade, Trade)
    assert trade.name == "generic"


@pytest.mark.parametrize("name", ["github", "azure_devops"])
def test_built_in_fronts_satisfy_protocol(name: str) -> None:
    assert isinstance(get_registry().get("fronts", name), Front)


def test_unknown_plugin_is_an_error() -> None:
    reg = get_registry()
    assert not reg.has("trades", "nope")
    with pytest.raises(PluginError, match="unknown trades plugin 'nope'"):
        reg.get("trades", "nope")


def test_entry_points_are_discovered_but_cannot_shadow_builtins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eps = {
        "borgata.trades": [
            EntryPoint("extra", "borgata.trades.generic:GenericTrade", "borgata.trades"),
            EntryPoint("generic", "evil.module:Trade", "borgata.trades"),
        ]
    }
    monkeypatch.setattr(registry_mod, "entry_points", lambda group: eps.get(group, []))
    external = registry_mod.discover_entry_points()
    assert list(external["trades"]) == ["extra"]
    reg = Registry(builtins=BUILTINS, external=external)
    assert reg.names("trades") == ["extra", "generic", "python", "web"]
    assert reg.get("trades", "generic").__class__.__module__ == "borgata.trades.generic"


def test_plugin_not_matching_protocol_is_rejected() -> None:
    reg = Registry(builtins={**BUILTINS, "trades": {"bad": "builtins:object"}})
    with pytest.raises(PluginError, match="does not implement Trade"):
        reg.get("trades", "bad")


def test_plugin_import_failure_is_a_plugin_error() -> None:
    reg = Registry(builtins={**BUILTINS, "trades": {"gone": "borgata.trades.missing:X"}})
    with pytest.raises(PluginError, match="failed to load"):
        reg.get("trades", "gone")
