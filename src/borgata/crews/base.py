"""Shared pieces for crew plugins: the base environment allowlist.

A hit's environment is built from scratch, never inherited. Only these variables are
copied from Borgata's own environment; everything else, in particular any ANTHROPIC_*,
CLAUDE_*, GH_*, AWS_* or token variable, stays behind.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

BASE_ALLOWLIST = (
    "HOME",
    "USER",
    "LOGNAME",
    "PATH",
    "SHELL",
    "TERM",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "UV_SYSTEM_CERTS",  # lets `uv run` inside a hit reach PyPI behind TLS interception
)


def base_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if source is None else source
    return {key: src[key] for key in BASE_ALLOWLIST if key in src}
