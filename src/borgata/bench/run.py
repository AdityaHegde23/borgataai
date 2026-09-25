"""`borgata bench run`: every case × configuration, then the report."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from borgata.bench import cases as cases_mod
from borgata.bench import report
from borgata.bench.cases import ConfigName
from borgata.bench.runner import ModelFactory, run_case
from borgata.bench.score import RunScore
from borgata.config import Settings


def run_all(
    cases_path: Path,
    settings: Settings,
    *,
    configs: list[str] | None = None,
    out_dir: Path | None = None,
    workdir: Path | None = None,
    model_factory: ModelFactory | None = None,
) -> tuple[list[RunScore], Path]:
    spec = cases_mod.load(cases_path)
    wanted = set(configs or [])
    chosen: list[ConfigName] = [c for c in spec.configurations if not wanted or str(c) in wanted]

    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}"
    work = workdir or (Path.home() / ".borgata" / "bench" / run_id)
    scores = [
        run_case(
            spec, case, config, base_settings=settings, workdir=work, model_factory=model_factory
        )
        for case in spec.cases
        for config in chosen
    ]
    return scores, report.write(scores, out_dir or settings.home / "bench" / "reports")
