#!/usr/bin/env bash
# claude-qwen.sh — an interactive Claude Code session on the local crew (qwen via Ollama).
#
# Usage: scripts/claude-qwen.sh [claude args...]
#
# - Every model alias (opus, sonnet, haiku) and every subagent maps to the local model,
#   so nothing in the session reaches a Claude model or a real API key.
# - Ollama serves one request at a time for the local model (D-060), so subagents queue.
# - QWEN_CAPO_CTX must equal Ollama's OLLAMA_CONTEXT_LENGTH (default 65536): Claude Code
#   compacts before it, instead of Ollama silently dropping the oldest turns (D-060).
#
# Env overrides: QWEN_CAPO_MODEL (default qwen4:35b-a3b-nvfp4), OLLAMA_URL (default http://localhost:11434)
set -euo pipefail

model=${QWEN_CAPO_MODEL:-qwen4:35b-a3b-nvfp4}
ollama_url=${OLLAMA_URL:-http://localhost:11434}
ctx=${QWEN_CAPO_CTX:-65536}

command -v claude >/dev/null || { echo "claude-qwen: claude CLI not on PATH" >&2; exit 1; }
curl -fsS "$ollama_url/api/tags" >/dev/null || { echo "claude-qwen: Ollama not reachable at $ollama_url" >&2; exit 1; }

export ANTHROPIC_BASE_URL="$ollama_url"
export ANTHROPIC_AUTH_TOKEN=ollama
export ANTHROPIC_API_KEY=""
export ANTHROPIC_DEFAULT_OPUS_MODEL="$model"
export ANTHROPIC_DEFAULT_SONNET_MODEL="$model"
export ANTHROPIC_DEFAULT_HAIKU_MODEL="$model"
export CLAUDE_CODE_SUBAGENT_MODEL="$model"
export CLAUDE_CODE_MAX_CONTEXT_TOKENS="$ctx"
# Keep the prompt append-only so Ollama reuses its cache (issue #35, crews/local_ollama.py).
export CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system
export CLAUDE_CODE_TOTAL_TOKENS_REMINDER=off

exec claude --model "$model" "$@"
