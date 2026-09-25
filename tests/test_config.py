from __future__ import annotations

from pathlib import Path

import pytest

from borgata.config import load_settings


def test_toml_values_and_relative_paths(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "borgata.toml").write_text(
        'rackets_root = "r"\ndata_dir = "d"\n[limits]\ncapo_retries_local = 7\n'
    )
    s = load_settings(tmp_path)
    assert s.rackets_root == tmp_path.resolve() / "r"
    assert s.db_path == tmp_path.resolve() / "d" / "borgata.db"
    assert s.limits.capo_retries_local == 7
    assert s.limits.capo_wall_clock_min == 45


def test_env_overrides_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "borgata.toml").write_text('rackets_root = "r"\n')
    monkeypatch.setenv("RACKETS_ROOT", "/abs/rackets")
    monkeypatch.setenv("BORGATA_LIMITS__CAPO_RETRIES_LOCAL", "9")
    s = load_settings(tmp_path)
    assert s.rackets_root == Path("/abs/rackets")
    assert s.limits.capo_retries_local == 9


def test_repo_config_loads() -> None:
    s = load_settings()
    assert s.migrations_dir.is_dir()
    assert s.data_dir.name == "data"
