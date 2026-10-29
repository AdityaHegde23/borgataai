---
name: local-session-rules
description: "When Claude Code runs on the local model (qwen via Ollama) — queue subagents, one at a time"
metadata:
  node_type: memory
  type: feedback
  originSessionId: bf4c16d3-a164-4cf4-b4f8-c1d328aa6e72
  modified: 2026-09-29T23:10:41.619Z
---

When this repo's Claude Code session runs on the local model, queue subagents one at a
time. Ollama serves qwen3.8 one request at a time (D-060, 2026-10-29), and two conversations
would evict each other's prompt cache. Keep tool outputs and
context small. Don will say when Claude Opus is back.

**Why:** Don, 2026-09-29: "no parallel subagents any sub agents will have to be queued since its local".
Tried two slots 2026-10-28 (D-059); Ollama doesn't run this model in parallel, so back to one (D-060).
**How to apply:** one Agent call at a time; prefer doing work directly. Launch with scripts/claude-qwen.sh.
Related: [[handoff-quiet-ui]], [[borgata-routing-rules]].
