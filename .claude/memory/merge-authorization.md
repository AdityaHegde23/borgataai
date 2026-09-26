---
name: merge-authorization
description: Don told Claude to merge Borgata PRs itself (2026-09-26); use the REST API since gh GraphQL calls lack read:org
metadata:
  type: feedback
---

On 2026-09-26 Don said "You merge the PRs!" for the Borgata repo. Claude may merge its own reviewed PRs into main after tests, ruff, pyright and gitleaks pass.

**Why:** Don doesn't want to be the merge bottleneck.
**How to apply:** create and merge PRs with `gh api repos/AdityaHegde23/borgataai/pulls` and `gh api -X PUT .../pulls/<n>/merge -f merge_method=merge` — `gh pr edit/merge` GraphQL paths fail (token lacks read:org), and a failed retarget once merged a stack into its intermediate branches. Target main directly; avoid stacked PRs. This covers Borgata's own repo only — racket repos keep the "agents never merge" rule. See [[github-personal-account]].
