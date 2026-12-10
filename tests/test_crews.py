from __future__ import annotations

import pytest

from borgata.config import ClaudeCrewSettings, LocalCrewSettings
from borgata.crews.base import BASE_ALLOWLIST
from borgata.crews.claude import ClaudeCrew
from borgata.crews.local_ollama import PREFIX_STABLE_ENV, LocalOllamaCrew
from borgata.plugins.protocols import Crew
from borgata.plugins.registry import get_registry

HOSTILE = {
    "HOME": "/home/don",
    "PATH": "/usr/bin",
    "ANTHROPIC_API_KEY": "sk-ant-real-key",
    "ANTHROPIC_BASE_URL": "http://evil",
    "ANTHROPIC_AUTH_TOKEN": "tok",
    "ANTHROPIC_MODEL": "x",
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "CLAUDE_CODE_MODEL_CAPABILITIES": "mid_conv_system",
    "CLAUDE_CODE_TOTAL_TOKENS_REMINDER": "countdown",
    "GH_TOKEN": "ghp_x",
    "AWS_SECRET_ACCESS_KEY": "aws",
    "OPENAI_API_KEY": "sk-x",
}


def test_claude_crew_env_has_no_anthropic_or_secret_variables() -> None:
    env = ClaudeCrew().build_env(HOSTILE)
    assert env == {"HOME": "/home/don", "PATH": "/usr/bin"}
    assert not any(k.startswith(("ANTHROPIC_", "CLAUDE_")) for k in env)


def test_local_crew_env_points_at_ollama_and_nothing_else() -> None:
    env = LocalOllamaCrew(LocalCrewSettings(ollama_url="http://localhost:9999")).build_env(HOSTILE)
    assert env == {
        "HOME": "/home/don",
        "PATH": "/usr/bin",
        "ANTHROPIC_BASE_URL": "http://localhost:9999",
        "ANTHROPIC_AUTH_TOKEN": "ollama",
        "ANTHROPIC_API_KEY": "",
        "CLAUDE_CODE_MODEL_CAPABILITIES": "-mid_conv_system",
        "CLAUDE_CODE_TOTAL_TOKENS_REMINDER": "off",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "131072",
    }


def test_local_crew_prefix_switches_are_constants_not_inherited() -> None:
    # Borgata's own CLAUDE_* values never reach a hit; the local crew sets its own (#35).
    env = LocalOllamaCrew().build_env(HOSTILE)
    assert {k: env[k] for k in PREFIX_STABLE_ENV} == PREFIX_STABLE_ENV
    assert "CLAUDE_CODE_USE_BEDROCK" not in env
    assert not set(PREFIX_STABLE_ENV) & set(ClaudeCrew().build_env(HOSTILE))


def test_local_crew_tells_claude_code_the_real_window() -> None:
    # Without it Claude Code assumes 200k, never compacts, and Ollama drops the task (D-060).
    env = LocalOllamaCrew(LocalCrewSettings(num_ctx=32768)).build_env(HOSTILE)
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "32768"
    assert "CLAUDE_CODE_MAX_CONTEXT_TOKENS" not in ClaudeCrew().build_env(HOSTILE)


def test_envs_only_contain_allowlisted_keys() -> None:
    local_extra = {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"}
    local_extra |= {"CLAUDE_CODE_MAX_CONTEXT_TOKENS"}
    local_extra |= set(PREFIX_STABLE_ENV)
    source = {**HOSTILE, **{k: "v" for k in BASE_ALLOWLIST}}
    assert set(ClaudeCrew().build_env(source)) == set(BASE_ALLOWLIST)
    assert set(LocalOllamaCrew().build_env(source)) == set(BASE_ALLOWLIST) | local_extra


def test_args_and_cost() -> None:
    local = LocalOllamaCrew(LocalCrewSettings(model="qwen-test"))
    assert local.claude_args(5.0) == ["--model", "qwen-test"]
    assert local.cost_usd({"total_cost_usd": 3.0}) == 0.0
    claude = ClaudeCrew(ClaudeCrewSettings(model="opus"))
    assert claude.claude_args(5) == ["--model", "opus", "--max-budget-usd", "5.00"]
    assert claude.claude_args(None) == ["--model", "opus"]
    assert claude.cost_usd({"total_cost_usd": 1.5}) == 1.5


@pytest.mark.parametrize("name", ["local", "claude"])
def test_crews_are_registered_and_satisfy_protocol(name: str) -> None:
    crew = get_registry().get("crews", name)
    assert isinstance(crew, Crew) and crew.name == name
