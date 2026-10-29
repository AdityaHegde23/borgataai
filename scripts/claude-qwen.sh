#!/usr/bin/env bash
# claude-qwen.sh — an interactive Claude Code session on the local crew (qwen via Ollama).
#
# Usage: scripts/claude-qwen.sh [claude args...]
#
# - Every model alias (opus, sonnet, haiku) and every subagent maps to the local model,
#   so nothing in the session reaches a Claude model or a real API key.
# - Ollama serves two requests at once (D-059, docs/PROJECT.md §6.2), so at most two
#   subagents should run in parallel; queue the rest.
# - Ollama must run with OLLAMA_CONTEXT_LENGTH=65536 or the system prompt is cut off.
#
# Env overrides: QWEN_CAPO_MODEL (default qwen3.8:27b), OLLAMA_URL (default http://localhost:11434)
set -euo pipefail

model=${QWEN_CAPO_MODEL:-qwen3.8:27b}
ollama_url=${OLLAMA_URL:-http://localhost:11434}

command -v claude >/dev/null || { echo "claude-qwen: claude CLI not on PATH" >&2; exit 1; }
curl -fsS "$ollama_url/api/tags" >/dev/null || { echo "claude-qwen: Ollama not reachable at $ollama_url" >&2; exit 1; }

export ANTHROPIC_BASE_URL="$ollama_url"
export ANTHROPIC_AUTH_TOKEN=ollama
export ANTHROPIC_API_KEY=""
export ANTHROPIC_DEFAULT_OPUS_MODEL="$model"
export ANTHROPIC_DEFAULT_SONNET_MODEL="$model"
export ANTHROPIC_DEFAULT_HAIKU_MODEL="$model"
export CLAUDE_CODE_SUBAGENT_MODEL="$model"

exec claude --model "$model" "$@"
