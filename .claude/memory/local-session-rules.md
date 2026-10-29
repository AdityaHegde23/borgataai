---
name: local-session-rules
description: "When Claude Code runs on the local model (qwen via Ollama) — at most two subagents at once, queue the rest"
metadata:
  node_type: memory
  type: feedback
  originSessionId: bf4c16d3-a164-4cf4-b4f8-c1d328aa6e72
  modified: 2026-09-29T23:10:41.619Z
---

When this repo's Claude Code session runs on the local model, run at most two subagents
at once and queue the rest. Ollama has two slots (OLLAMA_NUM_PARALLEL 2, D-059, set
2026-10-28 at Don's request); a third request just waits inside Ollama. Keep tool outputs and
context small. Don will say when Claude Opus is back.

**Why:** Don, 2026-09-29: "no parallel subagents any sub agents will have to be queued since its local".
Updated 2026-10-28: Don asked to move to the parallel setup (2 slots, 64k, q8_0 KV cache).
**How to apply:** at most two Agent calls in flight; prefer doing work directly. Launch with scripts/claude-qwen.sh.
Related: [[handoff-quiet-ui]], [[borgata-routing-rules]].
