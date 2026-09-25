"""Tool plumbing: a tool is an argument model plus a function bound to the tick context."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from borgata.agentshell import Tool
from borgata.consigliere.context import TickContext
from borgata.db import family

ToolFn = Callable[[TickContext, Any], str]
__all__ = ["NoArgs", "Tool", "ToolFn", "as_text", "clear_pending", "pending", "set_pending"]


class NoArgs(BaseModel):
    pass


def as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=1, default=str, ensure_ascii=False)


# Pending interrupts (send_capo, call_sitdown) survive in the DB so a re-run of the tool on
# resume — LangGraph re-executes the interrupted node — never enqueues twice.


def pending(ctx: TickContext) -> dict[str, Any] | None:
    return family.get_json(ctx.conn, f"consigliere_pending:{ctx.racket.id}")


def set_pending(ctx: TickContext, value: dict[str, Any]) -> None:
    family.put_json(ctx.conn, f"consigliere_pending:{ctx.racket.id}", value)


def clear_pending(ctx: TickContext) -> None:
    family.delete(ctx.conn, f"consigliere_pending:{ctx.racket.id}")
