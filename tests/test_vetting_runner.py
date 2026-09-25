"""The vetting runner: family steps always, then trade, then manifest; fail closed."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from borgata.config import VettingSettings
from borgata.plugins.protocols import VettingStepSpec
from borgata.plugins.registry import BUILTINS, Registry, get_registry
from borgata.vetting.report import VettingReport, trim
from borgata.vetting.runner import FAMILY_STEPS, run_vetting
from tests.vetting_fixtures import (
    BRANCH,
    FAKE_KEY,
    FakeTrade,
    commit,
    git,
    needs_gitleaks,
    new_turf,
    racket,
    vetting_settings,
)

pytestmark = needs_gitleaks

FAKE_REGISTRY = Registry(
    builtins={
        **BUILTINS,
        "trades": {**BUILTINS["trades"], "fake": "tests.vetting_fixtures:FakeTrade"},
        "vetting_steps": {**BUILTINS["vetting_steps"], "boom": "tests.vetting_fixtures:BoomStep"},
    }
)


@pytest.fixture(autouse=True)
def _reset_fake_trade() -> Iterator[None]:
    FakeTrade.specs = []
    yield
    FakeTrade.specs = []


@pytest.fixture
def turf(tmp_path: Path) -> Path:
    path = new_turf(tmp_path / "turf")
    commit(path, "feat: add module", {"src/app.py": "print('hi')\n"})
    return path


def _vet(
    turf: Path,
    *,
    registry: Registry = FAKE_REGISTRY,
    trade: str = "fake",
    base: str = "main",
    allowed_paths: Sequence[str] = (),
    settings: VettingSettings | None = None,
    **racket_settings: object,
) -> VettingReport:
    return run_vetting(
        racket(turf, trade=trade, **racket_settings),
        turf,
        base=base,
        branch=BRANCH,
        allowed_paths=allowed_paths,
        registry=registry,
        settings=settings or vetting_settings(),
    )


def _names(report: VettingReport) -> list[str]:
    return [s.name for s in report.steps]


def test_clean_turf_passes_on_head(turf: Path) -> None:
    report = _vet(turf, registry=get_registry(), trade="generic")
    assert report.passed, report.summary()
    assert _names(report) == list(FAMILY_STEPS)
    assert report.head_sha == git(turf, "rev-parse", "HEAD")
    assert report.base_sha == git(turf, "rev-parse", "main")
    assert report.summary().startswith(f"Vetting passed on {BRANCH}")


def test_trade_then_manifest_steps_are_appended_in_order(turf: Path) -> None:
    FakeTrade.specs = [VettingStepSpec("trade_check", "cmd", "true")]
    report = _vet(turf, vetting=[{"name": "manifest_check", "cmd": "true"}])
    assert report.passed, report.summary()
    assert _names(report) == [*FAMILY_STEPS, "trade_check", "manifest_check"]


def test_family_steps_cannot_be_removed(turf: Path) -> None:
    stripped = Registry(
        builtins={
            **BUILTINS,
            "trades": {"fake": "tests.vetting_fixtures:FakeTrade"},
            "vetting_steps": {},
        }
    )
    report = _vet(turf, registry=stripped, vetting=[])
    assert _names(report) == list(FAMILY_STEPS)
    assert report.passed, report.summary()


def test_family_steps_still_bite_whatever_the_trade_says(turf: Path) -> None:
    commit(turf, "feat: creds", {"creds.txt": f"{FAKE_KEY}\n"})
    FakeTrade.specs = [VettingStepSpec("ok", "cmd", "true")]
    report = _vet(turf)
    assert not report.passed
    assert [s.name for s in report.failed] == ["omerta"]
    assert FAKE_KEY not in report.summary()


def test_every_step_runs_after_a_failure(turf: Path) -> None:
    report = _vet(
        turf,
        vetting=[{"name": "first", "cmd": "exit 1"}, {"name": "second", "cmd": "echo ran"}],
    )
    assert not report.passed
    by_name = {s.name: s for s in report.steps}
    assert not by_name["first"].passed
    assert by_name["second"].passed
    assert "ran" in by_name["second"].output


def test_crashing_step_fails_closed(turf: Path) -> None:
    FakeTrade.specs = [VettingStepSpec("explodes", "boom")]
    report = _vet(turf)
    assert not report.passed
    step = report.failed[0]
    assert step.name == "explodes"
    assert "step crashed: RuntimeError: kaboom" in step.output


def test_unknown_step_fails_closed(turf: Path) -> None:
    FakeTrade.specs = [VettingStepSpec("mystery", "no_such_step")]
    report = _vet(turf)
    assert [s.name for s in report.failed] == ["mystery"]


def test_unknown_trade_fails_closed(turf: Path) -> None:
    report = _vet(turf, trade="nope")
    assert [s.name for s in report.failed] == ["trade:nope"]


def test_invalid_manifest_entry_fails_closed(turf: Path) -> None:
    report = _vet(turf, vetting=[{"name": "no_cmd"}])
    assert [s.name for s in report.failed] == ["manifest[0]"]


def test_missing_base_fails(turf: Path) -> None:
    report = _vet(turf, base="does-not-exist")
    assert not report.passed
    assert report.steps[0].name == "refs"


def test_head_moving_during_vetting_fails(turf: Path) -> None:
    sneaky = "git -c user.name=x -c user.email=x@example.com commit -q --allow-empty -m 'chore: x'"
    report = _vet(turf, vetting=[{"name": "sneaky", "cmd": sneaky}])
    assert not report.passed
    assert "head_unchanged" in [s.name for s in report.failed]


def test_missing_gitleaks_fails_omerta_closed(turf: Path) -> None:
    report = _vet(turf, settings=vetting_settings(gitleaks_bin="/nonexistent/gitleaks"))
    assert not report.passed
    assert [s.name for s in report.failed] == ["omerta"]


def test_scope_uses_the_contracts_allowed_paths(turf: Path) -> None:
    assert _vet(turf, allowed_paths=["src/**"]).passed
    report = _vet(turf, allowed_paths=["docs/**"])
    assert [s.name for s in report.failed] == ["scope"]


def test_output_is_trimmed_keeping_the_tail(turf: Path) -> None:
    noisy = "python3 -c \"print('x' * 10000); print('THE-END')\"; exit 1"
    report = _vet(turf, vetting=[{"name": "noisy", "cmd": noisy}])
    step = report.failed[0]
    assert len(step.output) < 4100
    assert step.output.startswith("[... ")
    assert "THE-END" in step.output
    summary = report.summary()
    assert "## noisy failed" in summary
    assert "Passed: omerta, scope, commit_hygiene." in summary


def test_trim() -> None:
    assert trim("short", 10) == "short"
    out = trim("a" * 20 + "tail", 4)
    assert out.endswith("\ntail")
    assert "20 chars trimmed" in out


def test_report_detail_has_no_output(turf: Path) -> None:
    detail = _vet(turf).as_detail()
    assert detail["passed"] is True
    assert [s["name"] for s in detail["steps"]] == list(FAMILY_STEPS)
    assert all("output" not in s for s in detail["steps"])
