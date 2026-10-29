"""The `local` crew: Claude Code talking to Qwen through Ollama's Anthropic endpoint (§6.4)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from borgata.config import LocalCrewSettings
from borgata.crews.base import base_env
from borgata.models import CrewName

# Fixed Claude Code switches for local hits (issue #35), set explicitly, never inherited.
# Claude Code (2.1.x) sends `role: "system"` turns inside `messages` to first-party-looking
# endpoints: the environment block, plus a `<total_tokens>` note after every tool result.
# Ollama's renderer folds every system turn into the one system block at the top of the
# prompt, after the tool schemas, so the prompt changes early on every turn. A hybrid/recurrent
# model like Qwen can only resume from context checkpoints near the end of the last prompt,
# so each turn re-read the whole prompt ("forcing full prompt re-processing").
# With these, the conversation is append-only and each turn reuses the slot's cache.
PREFIX_STABLE_ENV = {
    # Turn off mid-conversation system turns; the environment goes into the first user turn.
    "CLAUDE_CODE_MODEL_CAPABILITIES": "-mid_conv_system",
    # The token countdown means nothing for a local context; don't send it.
    "CLAUDE_CODE_TOTAL_TOKENS_REMINDER": "off",
}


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
            **PREFIX_STABLE_ENV,
            # Claude Code assumes 200k for a model it doesn't know, so it never compacts. Past
            # num_ctx Ollama drops the oldest turns, the task with them, and Qwen's template
            # then fails every retry with 500 "no user query found in messages" (D-060).
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(self.settings.num_ctx),
        }

    def claude_args(self, budget_usd: float | None) -> list[str]:
        return ["--model", self.model]  # no budget: local hits cost nothing

    def cost_usd(self, result: Mapping[str, Any]) -> float:
        return 0.0  # Claude Code prices local tokens as if they were Anthropic's; ignore it
