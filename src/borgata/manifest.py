"""Racket spec: the fields Don sets when enlisting a racket (docs/PROJECT.md §7.1).

A racket may carry an optional `<racket>/.borgata/racket.yaml` with the same schema; if it
does, enlisting starts from it. Either way the database is authoritative afterwards.
Plugin names are checked against the registry by the Recruiter, not here.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from borgata.gitident import EMAIL_PATTERN, NAME_MAX, NAME_PATTERN

MANIFEST_RELPATH = Path(".borgata") / "racket.yaml"

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
PluginName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
Crew = Literal["local", "claude"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _relative_path(value: str) -> str:
    """Manifest paths are relative to the racket root and may not climb out of it."""
    p = PurePosixPath(value)
    if p.is_absolute() or value.startswith("~") or ".." in p.parts:
        raise ValueError(f"path must be relative to the racket root: {value!r}")
    return value


class Paths(_Strict):
    """Optional files in the racket repo; if present they are raw sources for the dossier."""

    context: str = ".borgata/context.md"
    rules: str = ".borgata/rules.md"

    @field_validator("context", "rules")
    @classmethod
    def _relative(cls, v: str) -> str:
        return _relative_path(v)


class Git(_Strict):
    base_branch: Annotated[str, StringConstraints(min_length=1)]
    branch_prefix: str = "agent/"
    # Who Borgata's commits are authored and committed as (D-025); both or neither.
    author_name: (
        Annotated[
            str,
            StringConstraints(
                min_length=1, max_length=NAME_MAX, strip_whitespace=True, pattern=NAME_PATTERN
            ),
        ]
        | None
    ) = None
    author_email: (
        Annotated[str, StringConstraints(pattern=EMAIL_PATTERN, max_length=254)] | None
    ) = None

    @model_validator(mode="after")
    def _identity_pair(self) -> Git:
        if (self.author_name is None) != (self.author_email is None):
            raise ValueError("git.author_name and git.author_email must be set together")
        return self


class VettingCmd(_Strict):
    name: PluginName
    cmd: Annotated[str, StringConstraints(min_length=1)]


class CapoTools(_Strict):
    allow: list[str] = []
    deny: list[str] = []


class Limits(_Strict):
    """Unset fields fall back to the family defaults in config/borgata.toml."""

    capo_wall_clock_min: Annotated[int, Field(gt=0)] | None = None
    capo_retries_local: Annotated[int, Field(ge=0)] | None = None
    claude_budget_usd_per_job: Annotated[float, Field(ge=0)] | None = None
    consigliere_steps_per_tick: Annotated[int, Field(gt=0)] | None = None


class OldJobs(_Strict):
    sources: list[str] = []

    @field_validator("sources")
    @classmethod
    def _relative(cls, v: list[str]) -> list[str]:
        return [_relative_path(s) for s in v]


class ImportIssues(_Strict):
    """Import open tasks carrying this label from the racket's front as jobs (D-029)."""

    label: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.:/-]{0,49}$")] = (
        "borgata"
    )


class Manifest(_Strict):
    id: Slug
    name: Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
    trade: PluginName
    front: PluginName
    git: Git
    description: str | None = None
    priority: Literal["P1", "P2", "P3", "P4"] = "P3"
    blessed: bool = False  # ignored at recruitment: new rackets are always unblessed
    crew: Crew = "local"
    consigliere_crew: Crew = "local"
    allow_escalation: bool = True
    deadline: date | None = None
    paths: Paths = Paths()
    associates: list[PluginName] = []
    vetting: list[VettingCmd] = []
    capo_tools: CapoTools = CapoTools()
    limits: Limits = Limits()
    old_jobs: OldJobs = OldJobs()
    import_issues: ImportIssues | None = None

    def settings_json(self) -> dict[str, object]:
        """The `rackets.settings` JSON column: git, vetting, capo_tools, limits, old_jobs,
        import_issues."""
        return self.model_dump(
            mode="json",
            include={"git", "vetting", "capo_tools", "limits", "old_jobs", "import_issues"},
            exclude_none=True,
        )


class ManifestError(Exception):
    def __init__(self, path: Path, problems: list[str]) -> None:
        self.path = path
        self.problems = problems
        super().__init__(f"{path}: " + "; ".join(problems))


def load_manifest(path: Path) -> Manifest:
    """Parse and validate one manifest file. Raises ManifestError with readable problems."""
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(path, [f"unreadable: {exc}"]) from exc
    except yaml.YAMLError as exc:
        raise ManifestError(path, [f"invalid YAML: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ManifestError(path, ["manifest must be a YAML mapping"])
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        raise ManifestError(path, problems_of(exc)) from exc


def problems_of(exc: ValidationError) -> list[str]:
    """Readable one-line problems, e.g. `git.base_branch: Field required`."""
    return [
        f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}" for err in exc.errors()
    ]
