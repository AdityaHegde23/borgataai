"""Model binding and prompt assembly for the Consigliere (§8.2.3).

The local crew is Qwen through Ollama (tool calling); the Claude crew uses the Anthropic
API with a key from Keychain (`borgata` / `anthropic_api_key`). With no key, a Claude-crew
Consigliere runs on the local crew instead (DECISIONS D-011) — code, not the model, decides.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables import Runnable

from borgata import keys
from borgata.consigliere.context import TickContext
from borgata.consigliere.tools import ALL
from borgata.db import ledger

PROMPTS = Path("config") / "consigliere" / "prompts"
RULES_CAP = 4000


def anthropic_key() -> str | None:
    return keys.anthropic_key()


def make_model(ctx: TickContext) -> BaseChatModel:
    if ctx.racket.consigliere_crew == "claude":
        key = anthropic_key()
        if key:
            from langchain_anthropic import ChatAnthropic

            return ChatAnthropic(  # type: ignore[call-arg]
                model_name=ctx.settings.crews.claude.api_model,
                api_key=key,  # type: ignore[arg-type]
                max_tokens_to_sample=4096,
                timeout=180,
                stop=None,
            )
        ledger.write(
            ctx.conn,
            ctx.actor,
            "consigliere_crew_fallback",
            racket_id=ctx.racket.id,
            detail={"reason": "no anthropic_api_key in Keychain; using the local crew"},
        )
        # Say what really runs: the hit row was made for the Claude crew (D-047).
        ctx.conn.execute(
            "UPDATE hits SET crew = 'local', model = ? WHERE id = ?",
            (ctx.settings.crews.local.model, ctx.hit_id),
        )
    from langchain_ollama import ChatOllama

    local = ctx.settings.crews.local
    return ChatOllama(
        model=local.model,
        base_url=local.ollama_url,
        temperature=0.2,
        num_ctx=local.num_ctx,
        reasoning=None if local.consigliere_think else False,
        keep_alive="10m",
        client_kwargs={"timeout": 600},
    )


def bind(model: BaseChatModel) -> Runnable[Any, Any]:
    return model.bind_tools([t.schema() for t in ALL])


def system_prompt(ctx: TickContext) -> str:
    home = ctx.settings.home
    parts = [
        (home / PROMPTS / "system.md").read_text(),
        (home / PROMPTS / "dossier.md").read_text(),
    ]
    hints = ctx.trade.contract_hints()
    if hints:
        parts.append("Trade notes for contracts:\n" + hints)
    rules = racket_rules(ctx)
    if rules:
        parts.append("This racket's own rules:\n" + rules)
    return "\n\n".join(parts)


def racket_rules(ctx: TickContext) -> str:
    base = str(ctx.racket.settings.get("git", {}).get("base_branch", "main"))
    out = subprocess.run(
        ["git", "-C", str(ctx.racket.racket_path), "show", f"{base}:{ctx.racket.rules_path}"],
        capture_output=True,
        text=True,
        timeout=30,
        errors="replace",
    )
    return out.stdout[:RULES_CAP] if out.returncode == 0 else ""
