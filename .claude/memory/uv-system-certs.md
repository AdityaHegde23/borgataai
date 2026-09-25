---
name: uv-system-certs
description: uv on this machine needs --system-certs to reach PyPI (TLS interception, UnknownIssuer)
metadata:
  type: reference
---

`uv sync` fails with `invalid peer certificate: UnknownIssuer` on this machine; `uv sync --system-certs` works (uses the macOS trust store). Seen 2026-09-24. Once deps are installed, `uv run` needs no flag.
