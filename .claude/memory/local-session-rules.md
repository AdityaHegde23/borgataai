---
name: local-session-rules
description: "When Claude Code runs on the local model (qwen via Ollama) — no parallel subagents, queue them"
metadata:
  node_type: memory
  type: feedback
  originSessionId: bf4c16d3-a164-4cf4-b4f8-c1d328aa6e72
  modified: 2026-09-29T23:10:41.619Z
---

When this repo's Claude Code session runs on the local model, never run subagents in
parallel: queue them one at a time (Ollama is a single local lane). Keep tool outputs and
context small. Don will say when Claude Opus is back.

**Why:** Don, 2026-09-29: "no parallel subagents any sub agents will have to be queued since its local".
**How to apply:** one Agent call at a time, wait for it to finish; prefer doing work directly.
Related: [[handoff-quiet-ui]], [[borgata-routing-rules]].
