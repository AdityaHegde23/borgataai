---
name: uv-system-certs
description: uv on this machine needs system certs to reach PyPI (TLS interception, UnknownIssuer)
metadata:
  type: reference
---

`uv sync` fails with `invalid peer certificate: UnknownIssuer` on this machine. Use `uv sync --system-certs`, or export `UV_SYSTEM_CERTS=1` — `uv run` also needs it whenever pyproject.toml changed and the project rebuilds (it fetches hatchling). Seen 2026-09-24.
