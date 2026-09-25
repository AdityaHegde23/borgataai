from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from borgata.manifest import Manifest, ManifestError, load_manifest

EXAMPLE = Path(__file__).resolve().parents[1] / "docs" / "PROJECT.md"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "racket.yaml"
    path.write_text(text)
    return path


def test_minimal_manifest_gets_defaults(tmp_path: Path) -> None:
    m = load_manifest(
        _write(
            tmp_path,
            "id: demo\nname: Demo\ntrade: generic\nfront: github\ngit:\n  base_branch: main\n",
        )
    )
    assert m.priority == "P3" and m.crew == "local" and m.blessed is False
    assert m.paths.dossier == ".borgata/dossier/"
    assert m.git.branch_prefix == "agent/"
    assert m.limits.capo_wall_clock_min is None  # family default applies later


def test_spec_example_manifest_parses(tmp_path: Path) -> None:
    doc = EXAMPLE.read_text()
    example = doc.split("### 7.1 Racket manifest")[1].split("```yaml\n", 1)[1].split("```", 1)[0]
    m = load_manifest(_write(tmp_path, example))
    assert m.id == "de-pipelines" and m.trade == "adf_dacpac" and m.front == "azure_devops"
    assert m.deadline == date(2026, 12, 31)
    assert [v.name for v in m.vetting] == ["dacpac_build", "adf_validate"]
    settings = m.settings_json()
    assert set(settings) == {"git", "vetting", "capo_tools", "limits", "old_jobs"}
    assert settings["limits"] == {
        "capo_wall_clock_min": 45,
        "capo_retries_local": 2,
        "claude_budget_usd_per_job": 5.0,
        "consigliere_steps_per_tick": 25,
    }


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("id: demo\n", "name"),
        ("- a\n- b\n", "mapping"),
        ("id: [unclosed\n", "invalid YAML"),
        ("id: Bad_ID\nname: x\ntrade: generic\nfront: github\ngit: {base_branch: main}\n", "id"),
        (
            "id: d\nname: x\ntrade: generic\nfront: github\ngit: {base_branch: main}\ntypo: 1\n",
            "typo",
        ),
        (
            "id: d\nname: x\ntrade: generic\nfront: github\ngit: {base_branch: main}\n"
            "paths: {context: ../other/context.md}\n",
            "paths.context",
        ),
        (
            "id: d\nname: x\ntrade: generic\nfront: github\ngit: {base_branch: main}\n"
            "old_jobs: {sources: [/etc]}\n",
            "old_jobs.sources",
        ),
        (
            "id: d\nname: x\ntrade: generic\nfront: github\ngit: {base_branch: main}\ncrew: opus\n",
            "crew",
        ),
    ],
)
def test_invalid_manifests_are_reported(tmp_path: Path, text: str, fragment: str) -> None:
    with pytest.raises(ManifestError) as exc:
        load_manifest(_write(tmp_path, text))
    assert fragment in str(exc.value)


def test_manifest_is_immutable() -> None:
    m = Manifest.model_validate(
        {
            "id": "d",
            "name": "D",
            "trade": "generic",
            "front": "github",
            "git": {"base_branch": "main"},
        }
    )
    with pytest.raises(ValueError):
        m.id = "other"  # type: ignore[misc]
