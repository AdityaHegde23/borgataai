"""Plugin registry: in-tree built-ins plus `borgata.<kind>` entry points (docs/PROJECT.md §5).

Built-ins are referenced by dotted path and imported lazily, so the core never imports a
concrete plugin module. Listing names never imports third-party code; only `get` does.
A built-in name can't be shadowed by an entry point.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from importlib.metadata import EntryPoint, entry_points

import structlog

from borgata.plugins.protocols import PLUGIN_KINDS, PROTOCOLS, PluginKind

log = structlog.get_logger(__name__)

BUILTINS: dict[PluginKind, dict[str, str]] = {
    "trades": {
        "generic": "borgata.trades.generic:GenericTrade",
        "python": "borgata.trades.python:PythonTrade",
        "web": "borgata.trades.web:WebTrade",
    },
    "crews": {
        "local": "borgata.crews.local_ollama:LocalOllamaCrew",
        "claude": "borgata.crews.claude:ClaudeCrew",
    },
    "fronts": {
        "github": "borgata.fronts.github:GitHubFront",
        "azure_devops": "borgata.fronts.azure_devops:AzureDevOpsFront",
        "local": "borgata.fronts.local:LocalFront",
    },
    "wire_channels": {
        "imessage": "borgata.wire.imessage:IMessageChannel",
        "facetime": "borgata.wire.facetime:FaceTimeChannel",
        "ntfy": "borgata.wire.ntfy:NtfyChannel",
    },
    "vetting_steps": {
        "omerta": "borgata.vetting.omerta:OmertaStep",
        "scope": "borgata.vetting.scope:ScopeStep",
        "commit_hygiene": "borgata.vetting.hygiene:CommitHygieneStep",
        "cmd": "borgata.vetting.cmd:CmdStep",
    },
}


class PluginError(Exception):
    pass


@dataclass
class Registry:
    builtins: dict[PluginKind, dict[str, str]]
    external: dict[PluginKind, dict[str, EntryPoint]] = field(default_factory=dict)

    def names(self, kind: PluginKind) -> list[str]:
        return sorted({*self.builtins.get(kind, {}), *self.external.get(kind, {})})

    def has(self, kind: PluginKind, name: str) -> bool:
        return name in self.builtins.get(kind, {}) or name in self.external.get(kind, {})

    def get(self, kind: PluginKind, name: str, *args: object) -> object:
        """Instantiate plugin `name` of `kind` and check it satisfies the kind's protocol.

        `args` go to the plugin's constructor (e.g. a crew's settings).
        """
        if not self.has(kind, name):
            known = ", ".join(self.names(kind)) or "none"
            raise PluginError(f"unknown {kind} plugin {name!r} (known: {known})")
        try:
            plugin = self._factory(kind, name)(*args)
        except Exception as exc:
            raise PluginError(f"{kind} plugin {name!r} failed to load: {exc}") from exc
        protocol = PROTOCOLS[kind]
        if not isinstance(plugin, protocol):
            raise PluginError(f"{kind} plugin {name!r} does not implement {protocol.__name__}")
        return plugin

    def _factory(self, kind: PluginKind, name: str) -> Callable[..., object]:
        if name in self.builtins.get(kind, {}):
            module_name, _, attr = self.builtins[kind][name].partition(":")
            return getattr(importlib.import_module(module_name), attr)
        return self.external[kind][name].load()


def discover_entry_points() -> dict[PluginKind, dict[str, EntryPoint]]:
    found: dict[PluginKind, dict[str, EntryPoint]] = {}
    for kind in PLUGIN_KINDS:
        found[kind] = {}
        for ep in entry_points(group=f"borgata.{kind}"):
            if ep.name in BUILTINS[kind]:
                log.warning("plugin_shadowing_ignored", kind=kind, name=ep.name, value=ep.value)
                continue
            found[kind][ep.name] = ep
    return found


@cache
def get_registry() -> Registry:
    return Registry(builtins=BUILTINS, external=discover_entry_points())
