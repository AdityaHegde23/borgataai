"""The environment of every vetting subprocess, built from scratch by allowlist.

Vetting commands come from trades and manifests and run on turf a Capo just wrote, so they
get only what a build needs. Nothing else is copied, in particular no ANTHROPIC_*, CLAUDE_*,
GH_*, AWS_*, GIT_* or token variables. Kept separate from the crews' allowlist on purpose:
the core never imports crew plugins.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

ALLOWLIST = (
    "HOME",
    "USER",
    "LOGNAME",
    "PATH",
    "SHELL",
    "TERM",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "UV_SYSTEM_CERTS",  # lets `uv run` reach PyPI behind TLS interception
)


def build_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if source is None else source
    return {key: src[key] for key in ALLOWLIST if key in src}
