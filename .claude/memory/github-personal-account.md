---
name: github-personal-account
description: Borgata's repo is AdityaHegde23/borgataai on github.com; gh's default login is a work GHE host, so use the personal token
metadata:
  type: reference
---

Repo: https://github.com/AdityaHegde23/borgataai (private, created 2026-09-24). `gh` is logged in to a work GitHub Enterprise host by default, not github.com. For this repo, run gh/git with the personal token from the gitignored `.envrc`: `source .envrc && GH_HOST=github.com gh ...`, and push with `git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push`. Never print the token (use `gitleaks --redact`).
