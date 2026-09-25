---
name: autonomy-mandate
description: Don asked (2026-09-24) to build all remaining phases autonomously, log own decisions in docs/DECISIONS.md, stop only for blockers
metadata:
  type: feedback
---

On 2026-09-24 Don said: proceed through every remaining phase without checking in; he reviews once all phases are complete unless there's a blocker. Decisions: make the one that best serves the project's intent; he may patch later. Every major decision made without him goes into ONE doc: `docs/DECISIONS.md` (plus the spec as usual).

**Why:** he wants momentum and a single place to audit choices afterwards.
**How to apply:** don't ask questions mid-phase; pick, record in DECISIONS.md with the reason, keep going. Build with Claude Opus fully (don't lean on Qwen for building Borgata). Still never merge PRs yourself — stack phase branches/PRs for him. See [[borgata-routing-rules]].
