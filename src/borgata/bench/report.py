"""The comparison report (§18): one table per case, then totals per configuration."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from borgata.bench.score import RunScore


def _pct(value: float | None) -> str:
    return "–" if value is None else f"{value:.0%}"


def render(scores: list[RunScore], *, title: str = "Replay benchmark") -> str:
    lines = [f"# {title} — {datetime.now(UTC):%Y-%m-%d %H:%M} UTC", ""]
    by_case: dict[str, list[RunScore]] = defaultdict(list)
    for s in scores:
        by_case[s.case].append(s)
    head = (
        "| Config | Outcome | Vetting | Convention match | Interventions | Hits | "
        "Escalations | Wall time | Tokens in/out | Claude $ |"
    )
    rule = "|---|---|---|---|---|---|---|---|---|---|"
    for case, runs in by_case.items():
        lines += [f"## {case}", "", head, rule]
        for s in runs:
            lines.append(
                f"| {s.config} | {s.outcome} | {'pass' if s.vetting_passed else 'fail'} | "
                f"{_pct(s.convention_match)} | {s.interventions} | {s.hits} | {s.escalations} | "
                f"{s.wall_s:.0f} s | {s.input_tokens:,}/{s.output_tokens:,} | "
                f"{s.claude_usd:.2f} |" + (f" {s.note}" if s.note else "")
            )
        lines.append("")
    lines += [
        "## Totals",
        "",
        "| Config | Runs | Vetting pass | PRs | Avg match | Interventions | Escalations | "
        "Wall time | Claude $ |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    by_config: dict[str, list[RunScore]] = defaultdict(list)
    for s in scores:
        by_config[s.config].append(s)
    for config, runs in by_config.items():
        matches = [s.convention_match for s in runs if s.convention_match is not None]
        avg = sum(matches) / len(matches) if matches else None
        lines.append(
            f"| {config} | {len(runs)} | {sum(s.vetting_passed for s in runs)}/{len(runs)} | "
            f"{sum(s.outcome == 'pr' for s in runs)} | {_pct(avg)} | "
            f"{sum(s.interventions for s in runs)} | {sum(s.escalations for s in runs)} | "
            f"{sum(s.wall_s for s in runs):.0f} s | {sum(s.claude_usd for s in runs):.2f} |"
        )
    lines += [
        "",
        "Convention match = overlap of files touched with the real historical change "
        "(Jaccard). Paperclip baseline: not run (not installed).",
    ]
    return "\n".join(lines) + "\n"


def write(scores: list[RunScore], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now(UTC):%Y-%m-%d-%H%M}.md"
    path.write_text(render(scores))
    return path
