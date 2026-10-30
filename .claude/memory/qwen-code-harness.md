---
name: qwen-code-harness
description: "Overnight hits run on Qwen Code (D-062); shell rules must be run_shell_command(...), and hits' \"tests pass\" claims are not trusted"
metadata:
  node_type: memory
  type: project
  originSessionId: 3bfe5499-50f2-4d90-8f22-bc905bb0118c
  modified: 2026-10-30T07:33:42.695Z
---

Since 2026-10-29 overnight hits run on Qwen Code (`QWEN_CAPO_HARNESS=qwen`, settings in
config/qwen-code/settings.json), not Claude Code: on the local model Claude Code hits only read
files and never wrote. Headless Qwen Code registers its shell tool only for rules named
`run_shell_command(<prefix>)`; `Bash(...)` rules leave the model with no shell (J1 then couldn't
test or commit, and still wrote "all green" in the night log). The runner re-checks every hit and
each hit writes a section in ../borgataai-turf/night/TASK-REPLIES.md.
Qwen Code also checks every part of a compound command (`cd x && uv run pytest | tail`): the
first Qwen night (2026-10-29, J0–J2) made 0 commits because cd/tail weren't allowed (D-063).
Smoke-test a new rule set with the real command shapes before a long run.

**Why:** a false self-report is worse than a timeout; Don reviews TASK-REPLIES.md in the morning.
**How to apply:** when adding allowed shell commands for Qwen Code, use the real tool name; judge
hits by the runner's check lines, not their own words. Work Don says was tested in Cursor needs
no re-test, but gitleaks still runs on the diff.
Related: [[ollama-no-user-query-500]], [[local-session-rules]].
