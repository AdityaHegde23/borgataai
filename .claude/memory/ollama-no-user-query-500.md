---
name: ollama-no-user-query-500
description: Ollama 500 "no user query found in messages" on long Claude Code hits = context overflow; fixed by CLAUDE_CODE_MAX_CONTEXT_TOKENS (D-060)
metadata:
  type: project
---

Night of 2026-10-28/29: the overnight run got 0 commits. Hits died with Ollama 500
"no user query found in messages" at 45-64k input tokens (num_ctx was 64k). Cause, verified
from transcripts: Claude Code assumes 200k for an unknown model and never compacts; Ollama
drops the oldest turns (the task) to fit num_ctx; Qwen's template then rejects every retry.
Other hits timed out because scripts/qwen-capo.sh lacked the prefix-stable switches the local
crew uses (#35), so each step re-read the whole prompt (1-2 min instead of seconds).

**Why:** Claude Code reads CLAUDE_CODE_MAX_CONTEXT_TOKENS as the real window for unknown models.
**How to apply:** any Claude Code on Ollama must set CLAUDE_CODE_MAX_CONTEXT_TOKENS = num_ctx
plus CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system and CLAUDE_CODE_TOTAL_TOKENS_REMINDER=off.
Ollama runs qwen35-arch one request at a time, so run one Claude Code conversation at a time
(two would evict each other's cache). Restart Ollama with `launchctl kickstart -k`, not
`brew services restart` (it rebuilds the plist and drops the env keys).
Speed (D-061): the MLX build (`qwen3.8:27b-mlx`) is fastest here; q8_0 at 7-9 tok/s was too slow for agent hits.
Related: [[local-session-rules]], [[borgata-routing-rules]].
