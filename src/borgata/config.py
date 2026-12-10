"""Family settings: config/borgata.toml, overridden by environment variables.

Precedence (highest first): BORGATA_* env vars, then the TOML file.
Relative paths resolve against the Borgata home (BORGATA_HOME, default: this repo).
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[2]


class FamilyLimits(BaseModel):
    """Family-wide defaults; a racket's manifest `limits` override them (§8.2.2)."""

    capo_wall_clock_min: int = 45
    capo_retries_local: int = 2
    claude_budget_usd_per_job: float = 5.0
    consigliere_steps_per_tick: int = 25


class DossierSettings(BaseModel):
    """Dossier caps (§7.4). Pages stay small so the local crew can read them whole."""

    page_max_chars: int = 6_000  # about 1,500 tokens; bigger writes are refused (split)
    read_max_chars: int = 12_000  # read_page truncates beyond this
    raw_max_lines: int = 200  # read_raw default window
    search_limit: int = 8


class LocalCrewSettings(BaseModel):
    model: str = "qwen4:35b-a3b-nvfp4"  # D-066
    ollama_url: str = "http://localhost:11434"
    # One context size for every caller, equal to Ollama's OLLAMA_CONTEXT_LENGTH: a request
    # with a different num_ctx makes Ollama reload the model (D-047).
    num_ctx: int = 65536  # fits Qwen4-35B-A3B in a 48 GB Mac's GPU budget (D-066)
    consigliere_think: bool = True  # planning and contracts benefit from thinking
    underboss_think: bool = False  # on: Jimmy thinks before a tool call; off: the call only


class ClaudeCrewSettings(BaseModel):
    model: str = "opus"  # Claude Code alias for Capo hits
    api_model: str = "claude-opus-5-5"  # API model id for Claude-crew Consigliere/Underboss ticks


class CrewSettings(BaseModel):
    local: LocalCrewSettings = LocalCrewSettings()
    claude: ClaudeCrewSettings = ClaudeCrewSettings()


class EngineSettings(BaseModel):
    """Underboss engine loop rules (§9; DECISIONS D-002, D-004, D-006, D-007)."""

    tick_s: float = 10.0
    local_capo_lanes: int = 1
    claude_capo_lanes: int = 3
    local_agent_lanes: int = 1
    claude_agent_lanes: int = 2
    idle_work_tick_min: int = 30  # startable work and no Capo: tick a racket this often
    stall_min: float = 10.0
    starvation_h: float = 6.0
    stale_racket_h: float = 24.0
    direct_dispatch: bool = False  # Phase 3: the Consigliere decides (D-007)
    consigliere_tick_h: float = 2.0
    underboss_agent: bool = True  # false: the engine runs alone (templates only)
    underboss_tick_h: float = 4.0
    underboss_crew: Literal["local", "claude"] = "local"
    morning_hour: int = 7  # local time; the Morning Word is due from this hour
    p1_word_s: float = 30.0  # how long a fired P1 waits for the agent's words (D-016)
    pr_poll_min: float = 10.0
    upgrade_wait_min: float = 20.0
    bank_close_at: float = 0.95
    upgrade_ceiling: float = 0.70
    bank_cooldown_h: float = 3.0


class VettingSettings(BaseModel):
    """Vetting runner defaults (§11)."""

    gitleaks_bin: str = "gitleaks"  # name on PATH or absolute path; missing = Omertà fails
    omerta_timeout_s: int = 300
    cmd_timeout_min: float = 20  # per `cmd` step, unless the spec sets its own
    output_chars: int = 4000  # per-step output kept in the report (the tail)


class BooksSettings(BaseModel):
    """The Books web app (§13). Always bound to 127.0.0.1; the host is not configurable."""

    port: int = 8765
    sse_poll_s: float = 2.0  # how often /events checks the ledger for changes
    upload_max_mb: int = 50  # per file dropped into a dossier's raw/
    tick_log_page_size: int = 50
    # How path links open on your machine; {path} is the absolute path.
    editor_url: str = "vscode://file{path}"


class WireConfig(BaseModel):
    """The Wire (§8.6): channel order, the iMessage handle (not a secret), dedupe window.

    The ntfy topic is a secret and lives in the Keychain ('borgata' / 'ntfy_topic').
    """

    channels: list[str] = ["imessage", "ntfy"]  # tried in order; first success wins
    wake_channels: list[str] = []  # rung too for "wake me" P1s, e.g. ["facetime"]
    imessage_to: str = ""  # phone number or Apple ID email; empty -> iMessage fails cleanly
    ntfy_server: str = "https://ntfy.sh"
    dedupe_hours: float = 6.0
    retry_minutes: float = 5.0  # first wait after a failed P1; doubles, capped at dedupe_hours
    send_timeout_s: float = 30.0


class P1Config(BaseModel):
    """Thresholds for the engine's P1 rules (§8.6)."""

    disk_min_free_pct: float = 5.0
    disk_min_free_gb: float = 2.0
    sitdown_open_hours: float = 4.0
    deadline_hours: float = 48.0
    denials_min: int = 5  # permission denials in one hit that count as a forbidden-action loop
    ledger_grace_s: float = 60.0  # re-scan this far behind the last evaluation (late commits)


class LookoutConfig(BaseModel):
    """The Lookout (§3): watches the Underboss heartbeat."""

    stale_minutes: float = 5.0
    interval_s: float = 60.0
    expect_engine: bool = True  # a missing heartbeat is a P1 too
    busy_timeout_s: float = 10.0


class AudienceSettings(BaseModel):
    """Jimmy's ear (§8.10). Speech libraries stay out of the engine."""

    name: str = "Jimmy"
    followup_s: float = 15.0
    conversation_s: float = 45.0
    moment_line: str = "One moment."
    # Said the moment a question goes to Qwen, while it works. Empty: say nothing.
    ack_lines: list[str] = ["On it.", "Let me check.", "One second.", "Give me a moment."]
    refuse_line: str = "I won't repeat that."
    sample_rate: int = 16000
    block_ms: int = 30
    # Quiet before the question is over; a mid-sentence pause is shorter than this.
    silence_ms: int = 3200
    # A short burst then this much quiet: transcribe early, and a bare "Jimmy" beeps at once.
    wake_quiet_ms: int = 450
    wake_max_ms: int = 1500
    min_speech_ms: int = 180
    idle_ms: int = 1000
    max_utterance_s: float = 20.0
    rms_threshold: float = 500.0
    voice: str = "am_michael"
    # Defaults for the Jimmy tab's Setup. The tab's choice wins (family keys jimmy_*).
    ear: Literal["parakeet", "lfm"] = "parakeet"
    mouth: Literal["kokoro", "lfm"] = "kokoro"
    # lfm: LFM answers small talk, Qwen the rest. lfm_only: LFM answers, hands off when it chooses.
    brain: Literal["qwen", "lfm", "lfm_only"] = "qwen"
    # repo@revision: the checkpoint runs its own code (trust_remote_code), so pin it
    lfm_model: str = "LiquidAI/LFM3-Omni-2B@ce2458cbce4ad970f92032ed94e3d18d30b04f9c"
    lfm_voice: str = "American English using a male voice"
    digest_hour: int = 3  # local time; the nightly memory digest (launchd)
    digest_wait_min: float = 30.0  # how long the digest waits for the agent lane


class AssociatesSettings(BaseModel):
    """Associates (§3.6): the registry file and the family-wide egress switch (§14)."""

    registry: Path = Path("config/associates.toml")
    allow_egress: bool = True  # False refuses hits of rackets that enabled an egress associate


class OldJobsSettings(BaseModel):
    """Old jobs (§12): index size and the local embedder for semantic search."""

    max_commits: int = 2000
    semantic: bool = True  # embed commits with the local model; falls back to lexical if down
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
    dossiers_root: Path = Path("data/dossiers")  # underboss/ and notebook/
    migrations_dir: Path = Path("migrations")
    # Capo worktrees. Must sit outside every git repo (including this one), or Claude Code
    # would pick up a parent CLAUDE.md.
    turf_root: Path = Path("~/.borgata/turf")
    claude_bin: str = "claude"
    limits: FamilyLimits = FamilyLimits()
    dossier: DossierSettings = DossierSettings()
    crews: CrewSettings = CrewSettings()
    engine: EngineSettings = EngineSettings()
    vetting: VettingSettings = VettingSettings()
    books: BooksSettings = BooksSettings()
    wire: WireConfig = WireConfig()
    p1: P1Config = P1Config()
    lookout: LookoutConfig = LookoutConfig()
    audience: AudienceSettings = AudienceSettings()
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
