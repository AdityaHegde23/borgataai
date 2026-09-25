"""The `local` crew: Claude Code talking to Qwen through Ollama's Anthropic endpoint (§6.4)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from borgata.config import LocalCrewSettings
from borgata.crews.base import base_env
from borgata.models import CrewName


class LocalOllamaCrew:
    name: CrewName = "local"

    def __init__(self, settings: LocalCrewSettings | None = None) -> None:
        self.settings = settings or LocalCrewSettings()
        self.model = self.settings.model

    def build_env(self, source: Mapping[str, str] | None = None) -> dict[str, str]:
        return {
            **base_env(source),
            "ANTHROPIC_BASE_URL": self.settings.ollama_url,
            "ANTHROPIC_AUTH_TOKEN": "ollama",
            "ANTHROPIC_API_KEY": "",
        }

    def claude_args(self, budget_usd: float | None) -> list[str]:
        return ["--model", self.model]  # no budget: local hits cost nothing

    def cost_usd(self, result: Mapping[str, Any]) -> float:
        return 0.0  # Claude Code prices local tokens as if they were Anthropic's; ignore it
