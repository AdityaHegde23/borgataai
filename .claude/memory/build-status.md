---
name: build-status
description: Where the Borgata build stands (2026-09-25): all phases built as stacked PRs #30→#46 + Phase 8 branch; what's left
metadata:
  type: project
---

As of 2026-09-25 all phases 0–8 are built, each as a stacked PR for Don to merge in order:
#30 (P0) → #36 (P1) → #41 (P2) → #42 (P3) → #43 (P4) → #44 (P5) → #45 (P6) → #46 (P7) → phase-8-bench (P8).
Decisions taken without Don: docs/DECISIONS.md (D-001…D-021). Parallel Opus agents built the
Books, vetting, dossier, Wire/Lookout/P1, associates/old-jobs and diagnosed the local cache
issue; the lead reviewed and integrated every branch.

**Why:** Don asked for autonomous completion ([[autonomy-mandate]]).
**How to apply:** new work goes on top of phase-8-bench (or main once merged); keep the
stacked order when rebasing. Agent worktrees start on `main` — tell them to
`git reset --hard <latest phase branch>` first.
