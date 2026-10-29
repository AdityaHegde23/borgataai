#!/usr/bin/env bash
# qwen-capo.sh — run one dev job on the local crew (qwen via Ollama) on its own turf.
#
# Usage: scripts/qwen-capo.sh <job-slug> <prompt | @prompt-file>
#
# - Creates a worktree at ../<repo>-turf/<job-slug> on branch agent/<job-slug>,
#   branched from the current HEAD.
# - Runs headless Claude Code against Ollama's Anthropic-compatible endpoint with
#   an environment built from an allowlist (env -i). Nothing from your shell,
#   including GH_TOKEN or real ANTHROPIC_* credentials, reaches the hit.
# - Never uses --dangerously-skip-permissions. Edits are auto-accepted; Bash is
#   limited to the tools listed in ALLOWED_TOOLS.
# - Writes the JSON result to ../<repo>-turf/logs/<job-slug>.json. Review the
#   diff on the job branch before merging anything.
#
# Env overrides: QWEN_CAPO_MODEL (default qwen3.8:27b), OLLAMA_URL (default http://localhost:11434),
#   QWEN_CAPO_BASE (branch a new turf starts from; default HEAD),
#   QWEN_CAPO_ALLOW (extra --allowedTools entries, one per line),
#   QWEN_CAPO_ADD_DIR (one extra directory the hit may read and write),
#   QWEN_CAPO_CTX (the model's context window = OLLAMA_CONTEXT_LENGTH; default 131072).
set -euo pipefail

die() { echo "qwen-capo: $*" >&2; exit 1; }

[[ $# -eq 2 ]] || die "usage: $0 <job-slug> <prompt | @prompt-file>"
slug=$1
prompt=$2
[[ $slug =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "job slug must be lowercase letters, digits and dashes"
if [[ $prompt == @* ]]; then
  prompt_file=${prompt#@}
  [[ -f $prompt_file ]] || die "prompt file not found: $prompt_file"
  prompt=$(<"$prompt_file")
fi

model=${QWEN_CAPO_MODEL:-qwen3.8:27b}
ollama_url=${OLLAMA_URL:-http://localhost:11434}
base=${QWEN_CAPO_BASE:-HEAD}
ctx=${QWEN_CAPO_CTX:-131072}

repo=$(git rev-parse --show-toplevel 2>/dev/null) || die "not inside a git repo"
git -C "$repo" rev-parse --verify -q HEAD >/dev/null || die "repo has no commits yet; commit first"
command -v claude >/dev/null || die "claude CLI not on PATH"
curl -fsS "$ollama_url/api/tags" >/dev/null || die "Ollama not reachable at $ollama_url"

turf_root="$(dirname "$repo")/$(basename "$repo")-turf"
turf="$turf_root/$slug"
branch="agent/$slug"
log_dir="$turf_root/logs"
mkdir -p "$log_dir"

if [[ -d $turf ]]; then
  echo "qwen-capo: reusing turf $turf" >&2
else
  git -C "$repo" worktree add -b "$branch" "$turf" "$base" >&2
fi

ALLOWED_TOOLS=(
  Read Edit Write Glob Grep
  "Bash(uv sync*)"
  "Bash(uv run pytest*)"
  "Bash(uv run ruff*)"
  "Bash(uv run pyright*)"
  "Bash(git status*)"
  "Bash(git diff*)"
  "Bash(git add*)"
  "Bash(git commit*)"
)
if [[ -n ${QWEN_CAPO_ALLOW:-} ]]; then
  while IFS= read -r tool; do
    [[ -n $tool ]] && ALLOWED_TOOLS+=("$tool")
  done <<<"$QWEN_CAPO_ALLOW"
fi
extra_args=()
[[ -n ${QWEN_CAPO_ADD_DIR:-} ]] && extra_args+=(--add-dir "$QWEN_CAPO_ADD_DIR")

contract="You are a Capo working on turf $turf, branch $branch.
Stay inside this worktree. Follow CLAUDE.md. Commit your work to $branch only; never push, merge or touch other branches.
When done, reply with a short summary of what changed and what you could not do.

Job:
$prompt"

cd "$turf"
env -i \
  HOME="$HOME" \
  USER="${USER:-}" \
  LOGNAME="${LOGNAME:-}" \
  PATH="$PATH" \
  SHELL="${SHELL:-/bin/zsh}" \
  TERM="${TERM:-dumb}" \
  LANG="${LANG:-en_US.UTF-8}" \
  TMPDIR="${TMPDIR:-/tmp}" \
  ${UV_SYSTEM_CERTS:+UV_SYSTEM_CERTS="$UV_SYSTEM_CERTS"} \
  ANTHROPIC_BASE_URL="$ollama_url" \
  ANTHROPIC_AUTH_TOKEN=ollama \
  ANTHROPIC_API_KEY="" \
  ANTHROPIC_DEFAULT_OPUS_MODEL="$model" \
  ANTHROPIC_DEFAULT_SONNET_MODEL="$model" \
  ANTHROPIC_DEFAULT_HAIKU_MODEL="$model" \
  CLAUDE_CODE_SUBAGENT_MODEL="$model" \
  CLAUDE_CODE_MAX_CONTEXT_TOKENS="$ctx" \
  CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system \
  CLAUDE_CODE_TOTAL_TOKENS_REMINDER=off \
  claude -p "$contract" \
    --model "$model" \
    --output-format json \
    --permission-mode acceptEdits \
    --allowedTools "${ALLOWED_TOOLS[@]}" \
    ${extra_args[@]+"${extra_args[@]}"} \
  | tee "$log_dir/$slug.json"

echo >&2
echo "qwen-capo: done. Review with: git -C \"$repo\" log --stat main..$branch" >&2
