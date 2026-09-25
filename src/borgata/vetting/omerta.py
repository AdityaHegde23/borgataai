"""Omertà: the family-wide secret scan (§11, §14), built on gitleaks.

Two entry points:

- `OmertaStep`, the vetting step: scans every line added by the commits in base..HEAD of
  a turf (the whole branch history, not just the net diff, since all of it gets pushed).
- `scan_text` / `is_clean`, for everything the Consigliere writes: contracts, dossier pages,
  facts and kick-ups (§8.2.1).

Both feed text to `gitleaks stdin` from a scratch directory with a Borgata-owned config
(gitleaks' default rules), `--ignore-gitleaks-allow` and an empty ignore path, so nothing a
Capo commits to the turf (`.gitleaks.toml`, `.gitleaksignore`, `gitleaks:allow` comments)
can switch a rule off. Secrets are redacted by gitleaks and never read back: a `Finding`
holds the rule and where it was, not what matched. If gitleaks is missing or errors, the
step fails and `is_clean` says no (fail closed).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

import structlog

from borgata.config import VettingSettings
from borgata.plugins.protocols import VettingResult, VettingStepSpec
from borgata.vetting import git
from borgata.vetting.env import build_env

log = structlog.get_logger(__name__)

_CONFIG = "[extend]\nuseDefault = true\n"


class OmertaError(Exception):
    """gitleaks could not give a verdict (missing, crashed, timed out, unreadable report)."""


@dataclass(frozen=True)
class Finding:
    rule_id: str
    line: int  # 1-based line in the scanned text
    file: str | None = None  # set by the vetting step
    commit: str | None = None  # set by the vetting step

    def describe(self) -> str:
        if self.file is None:
            return f"{self.rule_id} on line {self.line}"
        where = self.file + (f" (commit {self.commit[:12]})" if self.commit else "")
        return f"{self.rule_id} in {where}"


def scan_text(text: str, *, settings: VettingSettings | None = None) -> list[Finding]:
    """Findings in `text`; empty means clean. Raises OmertaError if gitleaks can't tell."""
    cfg = settings or VettingSettings()
    binary = shutil.which(cfg.gitleaks_bin)
    if binary is None:
        raise OmertaError(f"gitleaks not found ({cfg.gitleaks_bin!r})")
    with tempfile.TemporaryDirectory(prefix="borgata-omerta-") as tmp:
        scratch = Path(tmp)
        (scratch / "gitleaks.toml").write_text(_CONFIG)
        report = scratch / "report.json"
        try:
            out = subprocess.run(
                [
                    binary,
                    "stdin",
                    "--redact",
                    "--no-banner",
                    "--no-color",
                    "--log-level",
                    "error",
                    "--ignore-gitleaks-allow",
                    "--config",
                    str(scratch / "gitleaks.toml"),
                    "--gitleaks-ignore-path",
                    str(scratch),
                    "--report-format",
                    "json",
                    "--report-path",
                    str(report),
                    "--exit-code",
                    "1",
                ],
                input=text,
                capture_output=True,
                text=True,
                errors="replace",
                cwd=scratch,
                env=build_env(),
                timeout=cfg.omerta_timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise OmertaError(f"gitleaks timed out after {cfg.omerta_timeout_s}s") from exc
        except OSError as exc:
            raise OmertaError(f"gitleaks could not run: {exc}") from exc
        if out.returncode not in (0, 1) or out.stderr.strip():
            raise OmertaError(f"gitleaks failed (exit {out.returncode}): {out.stderr.strip()}")
        findings = _read_report(report)
    if out.returncode == 1 and not findings:
        raise OmertaError("gitleaks reported leaks but the report is empty")
    return findings


def is_clean(text: str, *, settings: VettingSettings | None = None) -> bool:
    """True only if gitleaks ran and found nothing."""
    try:
        return not scan_text(text, settings=settings)
    except OmertaError as exc:
        log.warning("omerta_unavailable", error=str(exc))
        return False


def _read_report(report: Path) -> list[Finding]:
    try:
        raw = json.loads(report.read_text())
    except (OSError, ValueError) as exc:
        raise OmertaError(f"unreadable gitleaks report: {exc}") from exc
    if not isinstance(raw, list):
        raise OmertaError("unexpected gitleaks report shape")
    # Only the rule and the line are read; Match/Secret stay behind even though redacted.
    return [
        Finding(rule_id=str(f.get("RuleID", "?")), line=int(f.get("StartLine", 0))) for f in raw
    ]


class OmertaStep:
    """Vetting step `omerta`: no secrets in any line the branch adds."""

    name = "omerta"

    def __init__(self, settings: VettingSettings | None = None) -> None:
        self.settings = settings or VettingSettings()

    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult:
        if not spec.base or not spec.head:
            return VettingResult(False, "Omertà needs the base and HEAD commits; failing closed.")
        try:
            patch = git.run(
                turf,
                "log",
                "-m",
                "-p",
                "-U0",
                "--no-color",
                "--no-ext-diff",
                "--no-textconv",
                "--format=commit %H",
                f"{spec.base}..{spec.head}",
            ).stdout
            text, origins = added_lines(patch)
            findings = scan_text(text, settings=self.settings)
        except (OmertaError, git.GitError, subprocess.TimeoutExpired) as exc:
            return VettingResult(False, f"Omertà could not scan, failing closed: {exc}")
        if not findings:
            return VettingResult(True, "No secrets found in the lines this branch adds.")
        located = [_locate(f, origins) for f in findings]
        lines = [f"Omertà found {len(located)} possible secret(s) (values not shown):"]
        lines += [f"- {f.describe()}" for f in located]
        lines.append(
            "Remove them from every commit on the branch (rewrite the commits; deleting them "
            "in a later commit is not enough) and use configuration or the Keychain instead."
        )
        return VettingResult(False, "\n".join(lines))


def _locate(finding: Finding, origins: dict[int, tuple[str | None, str | None]]) -> Finding:
    commit, file = origins.get(finding.line, (None, None))
    return replace(finding, file=file or "?", commit=commit)


def added_lines(patch: str) -> tuple[str, dict[int, tuple[str | None, str | None]]]:
    """Blank every line of a `git log -p` patch except added content, keeping line numbers.

    Returns the masked text and, per kept line number (1-based), its (commit, file).
    """
    masked: list[str] = []
    origins: dict[int, tuple[str | None, str | None]] = {}
    commit: str | None = None
    file: str | None = None
    in_header = False
    for number, line in enumerate(patch.split("\n"), start=1):
        kept = ""
        if line.startswith("commit "):
            commit, file, in_header = line[len("commit ") :].strip(), None, False
        elif line.startswith("diff --git "):
            file, in_header = None, True
        elif in_header and line.startswith("@@"):
            in_header = False
        elif in_header and line.startswith("+++ "):
            target = line[4:].strip()
            file = None if target == "/dev/null" else target.removeprefix("b/")
        elif not in_header and line.startswith("+"):
            kept = line[1:]
            origins[number] = (commit, file)
        masked.append(kept)
    return "\n".join(masked), origins
