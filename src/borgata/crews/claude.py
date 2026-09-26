"""The `claude` crew: Claude Code on Anthropic models with its own auth (§6.4).

No ANTHROPIC_* variable is set or passed through, so a hit can't be pointed at Ollama
or at a stray API key by accident; Claude Code uses its normal login.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from borgata.config import ClaudeCrewSettings
from borgata.crews.base import base_env
from borgata.models import CrewName


class ClaudeCrew:
    name: CrewName = "claude"

    def __init__(self, settings: ClaudeCrewSettings | None = None) -> None:
        self.settings = settings or ClaudeCrewSettings()
        self.model = self.settings.model

    def build_env(self, source: Mapping[str, str] | None = None) -> dict[str, str]:
        return base_env(source)

    def claude_args(self, budget_usd: float | None) -> list[str]:
        args = ["--model", self.model]
        if budget_usd is not None:
            args += ["--max-budget-usd", f"{budget_usd:.2f}"]
        return args

    def cost_usd(self, result: Mapping[str, Any]) -> float:
        return float(result.get("total_cost_usd") or 0.0)
