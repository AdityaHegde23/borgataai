"""The associates registry: `config/associates.toml`, id -> MCP server launch spec (§3.6).

Each entry is a stdio MCP server. `env` lists environment variable *names* only; their values
are secrets and live in the macOS Keychain (service "borgata", user "<associate>:<VAR>"),
resolved when a hit's MCP config is generated. `egress = true` marks an associate that sends
anything off the machine (§14, data locality).

    [associates.dev_db_readonly]
    command = "uvx"
    args = ["some-mcp-server", "--read-only"]
    env = ["DB_URL"]
    egress = false
    notes = "Read-only dev database."
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

# Same shape as the manifest's `associates` entries.
AssociateId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")]


class AssociateError(Exception):
    pass


class Associate(BaseModel):
    """One MCP server. Holds no secret values, only the names of the variables it needs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    command: Annotated[str, StringConstraints(min_length=1)]
    args: tuple[str, ...] = ()
    env: tuple[EnvName, ...] = ()
    egress: bool = False
    notes: str = ""


class _AssociatesFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    associates: dict[AssociateId, Associate] = {}


def load_associates(path: Path) -> dict[str, Associate]:
    """Read and validate the registry. A missing file means no associates."""
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise AssociateError(f"{path}: invalid TOML: {exc}") from exc
    try:
        parsed = _AssociatesFile.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise AssociateError(f"{path}: {problems}") from exc
    return dict(parsed.associates)
