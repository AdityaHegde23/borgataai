"""Vetting runner: every check a job's turf must pass before a PR (§11).

Order: the family-wide steps (Omertà, scope, commit hygiene), then the trade's steps, then
the manifest's extra `vetting:` commands. The family steps are built here, not looked up,
so no trade, manifest or registry can drop them. Every step runs even after a failure, so
the Capo gets the whole picture on retry. Anything that goes wrong counts as a failure:
an unknown step or trade, a crashing step, a missing base, HEAD moving during vetting.

Vetting only reports; the caller records the report (ledger, hit) and acts on it.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import structlog

from borgata import gitident
from borgata.config import VettingSettings
from borgata.models import Racket
from borgata.plugins.protocols import Trade, VettingStep, VettingStepSpec
from borgata.plugins.registry import Registry
from borgata.vetting import git
from borgata.vetting.cmd import CmdStep
from borgata.vetting.hygiene import CommitHygieneStep
from borgata.vetting.omerta import OmertaStep
from borgata.vetting.report import StepReport, VettingReport, trim
from borgata.vetting.scope import ScopeStep

log = structlog.get_logger(__name__)

FAMILY_STEPS = ("omerta", "scope", "commit_hygiene")


def run_vetting(
    racket: Racket,
    turf_path: Path,
    *,
    base: str,
    branch: str,
    allowed_paths: Sequence[str] = (),
    registry: Registry,
    settings: VettingSettings | None = None,
) -> VettingReport:
    """Vet the turf's HEAD against `base`. `passed` only if every step passed."""
    cfg = settings or VettingSettings()
    turf = turf_path.resolve()
    base_sha, head_sha = _safe_resolve(turf, base), _safe_resolve(turf, "HEAD")
    reports: list[StepReport] = []
    try:  # commands that commit do so as the racket's identity (D-025)
        identity = tuple(gitident.identity_env(racket).items())
    except gitident.IdentityError as exc:
        identity = ()
        reports.append(_failed("git_identity", "runner", str(exc)))
    context = VettingStepSpec(
        name="",
        base=base_sha,
        head=head_sha,
        branch=branch,
        branch_prefix=str(_git_settings(racket).get("branch_prefix", "agent/")),
        allowed_paths=tuple(allowed_paths),
        env=identity,
    )
    if base_sha is None or head_sha is None:
        missing = f"base {base!r}" if base_sha is None else "HEAD"
        reports.append(_failed("refs", "refs", f"{missing} does not resolve to a commit in {turf}"))

    family: list[tuple[VettingStepSpec, VettingStep]] = [
        (VettingStepSpec("omerta", "omerta"), OmertaStep(cfg)),
        (VettingStepSpec("scope", "scope"), ScopeStep(cfg)),
        (VettingStepSpec("commit_hygiene", "commit_hygiene"), CommitHygieneStep(cfg)),
    ]
    for spec, step in family:
        reports.append(_run_step(step, turf, _with_context(spec, context), cfg))

    specs, problems = _extra_specs(racket, registry)
    reports += problems
    for spec in specs:
        step = _load_step(registry, spec.step, cfg)
        if isinstance(step, StepReport):
            reports.append(replace(step, name=spec.name))
            continue
        reports.append(_run_step(step, turf, _with_context(spec, context), cfg))

    if head_sha is not None and _safe_resolve(turf, "HEAD") != head_sha:
        reports.append(_failed("head_unchanged", "runner", "HEAD moved while vetting ran"))

    passed = head_sha is not None and all(r.passed for r in reports)
    report = VettingReport(
        passed=passed,
        head_sha=head_sha or "",
        base_sha=base_sha or "",
        branch=branch,
        steps=tuple(reports),
    )
    log.info(
        "vetting_done",
        racket=racket.id,
        branch=branch,
        head=report.head_sha,
        passed=passed,
        failed=[r.name for r in report.failed],
    )
    return report


def _extra_specs(
    racket: Racket, registry: Registry
) -> tuple[list[VettingStepSpec], list[StepReport]]:
    """The trade's specs, then the manifest's; failures to get them become failed steps."""
    specs: list[VettingStepSpec] = []
    problems: list[StepReport] = []
    try:
        trade = cast(Trade, registry.get("trades", racket.trade))
        specs += list(trade.vetting(racket))
    except Exception as exc:
        problems.append(_failed(f"trade:{racket.trade}", "trade", f"trade vetting failed: {exc}"))
    for i, entry in enumerate(racket.settings.get("vetting", []) or []):
        spec = _manifest_spec(entry)
        if spec is None:
            problems.append(_failed(f"manifest[{i}]", "cmd", "invalid manifest vetting entry"))
        else:
            specs.append(spec)
    return specs, problems


def _manifest_spec(entry: object) -> VettingStepSpec | None:
    if not isinstance(entry, Mapping):
        return None
    data = cast(Mapping[str, Any], entry)
    name, cmd = data.get("name"), data.get("cmd")
    if not isinstance(name, str) or not name or not isinstance(cmd, str) or not cmd.strip():
        return None
    return VettingStepSpec(name=name, step="cmd", cmd=cmd)


def _load_step(registry: Registry, name: str, cfg: VettingSettings) -> VettingStep | StepReport:
    if name == "cmd":
        return CmdStep(cfg)
    try:
        return cast(VettingStep, registry.get("vetting_steps", name, cfg))
    except Exception as exc:
        return _failed(name, name, f"vetting step could not load: {exc}")


def _run_step(
    step: VettingStep, turf: Path, spec: VettingStepSpec, cfg: VettingSettings
) -> StepReport:
    started = time.monotonic()
    try:
        result = step.run(turf, spec)
        passed, output = bool(result.passed), str(result.output)
    except Exception as exc:  # a crashing step fails closed
        log.warning("vetting_step_crashed", step=spec.name, error=type(exc).__name__)
        passed, output = False, f"step crashed: {type(exc).__name__}: {exc}"
    duration = time.monotonic() - started
    return StepReport(spec.name, spec.step, passed, trim(output, cfg.output_chars), duration)


def _with_context(spec: VettingStepSpec, context: VettingStepSpec) -> VettingStepSpec:
    return replace(
        spec,
        base=context.base,
        head=context.head,
        branch=context.branch,
        branch_prefix=context.branch_prefix,
        allowed_paths=context.allowed_paths,
        env=context.env,
    )


def _failed(name: str, step: str, output: str) -> StepReport:
    return StepReport(name=name, step=step, passed=False, output=output, duration_s=0.0)


def _safe_resolve(turf: Path, ref: str) -> str | None:
    try:
        return git.resolve(turf, ref)
    except Exception:
        return None


def _git_settings(racket: Racket) -> Mapping[str, Any]:
    value = racket.settings.get("git", {})
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}
