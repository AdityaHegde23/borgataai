"""The Consigliere's racket-bound toolset (§8.2.1)."""

from __future__ import annotations

from borgata.consigliere.tools import actions, jobs, knowledge
from borgata.consigliere.tools.base import Tool

ALL: list[Tool] = [*jobs.TOOLS, *knowledge.TOOLS, *actions.TOOLS]
BY_NAME: dict[str, Tool] = {t.name: t for t in ALL}
