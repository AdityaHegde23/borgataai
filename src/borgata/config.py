"""Family settings: config/borgata.toml, overridden by environment variables.

Precedence (highest first): BORGATA_* env vars, then the TOML file.
Relative paths resolve against the Borgata home (BORGATA_HOME, default: this repo).
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[2]


class FamilyLimits(BaseModel):
    """Family-wide defaults; a racket's manifest `limits` override them (§8.2.2)."""

    capo_wall_clock_min: int = 45
    capo_retries_local: int = 2
    claude_budget_usd_per_job: float = 5.0
    consigliere_steps_per_tick: int = 25


class LocalCrewSettings(BaseModel):
    model: str = "qwen3.8:27b"
    ollama_url: str = "http://localhost:11434"


class ClaudeCrewSettings(BaseModel):
    model: str = "opus"


class CrewSettings(BaseModel):
    local: LocalCrewSettings = LocalCrewSettings()
    claude: ClaudeCrewSettings = ClaudeCrewSettings()


class AssociatesSettings(BaseModel):
    """Associates (§3.6): the registry file and the family-wide egress switch (§14)."""

    registry: Path = Path("config/associates.toml")
    allow_egress: bool = True  # False refuses hits of rackets that enabled an egress associate


class OldJobsSettings(BaseModel):
    """Old jobs (§12): index size and the local embedder for semantic search."""

    max_commits: int = 2000
    embed_url: str = "http://localhost:11434"
    embed_model: str = "nomic-embed-text"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BORGATA_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    home: Path = _REPO_ROOT
    data_dir: Path = Path("data")
    dossiers_root: Path = Path("data/dossiers")  # one folder per racket, plus underboss/
    migrations_dir: Path = Path("migrations")
    # Capo worktrees. Must sit outside every git repo (including this one), or Claude Code
    # would pick up a parent CLAUDE.md.
    turf_root: Path = Path("~/.borgata/turf")
    claude_bin: str = "claude"
    limits: FamilyLimits = FamilyLimits()
    crews: CrewSettings = CrewSettings()
    associates: AssociatesSettings = AssociatesSettings()
    old_jobs: OldJobsSettings = OldJobsSettings()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Init kwargs carry the TOML file's values, so env must win over them.
        return (env_settings, init_settings)

    @model_validator(mode="after")
    def _resolve_paths(self) -> Settings:
        self.home = self.home.expanduser().resolve()
        self.data_dir = self._under_home(self.data_dir)
        self.migrations_dir = self._under_home(self.migrations_dir)
        self.dossiers_root = self._under_home(self.dossiers_root)
        self.turf_root = self._under_home(self.turf_root)
        self.associates.registry = self._under_home(self.associates.registry)
        return self

    def _under_home(self, path: Path) -> Path:
        path = path.expanduser()
        return path if path.is_absolute() else self.home / path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "borgata.db"

    @property
    def hits_dir(self) -> Path:
        """Per-hit files: contract, MCP config, dossier snapshot, output."""
        return self.data_dir / "hits"


def load_settings(home: Path | None = None) -> Settings:
    """Load settings from `<home>/config/borgata.toml` plus environment overrides."""
    if home is None:
        env_home = os.environ.get("BORGATA_HOME")
        home = Path(env_home) if env_home else _REPO_ROOT
    home = home.expanduser().resolve()
    values: dict[str, Any] = _read_toml(home / "config" / "borgata.toml")
    values["home"] = home
    return Settings(**values)


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)
