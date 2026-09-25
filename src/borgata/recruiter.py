"""The Recruiter: registers rackets found under RACKETS_ROOT, always unblessed (§8.7).

Deterministic, no LLM. An agent never starts work because a folder appeared: new rackets
get `blessed = 0` and wait for Don. Rackets whose manifest is gone are archived, not
deleted. Invalid manifests (bad schema, unknown plugins, paths escaping the racket) are
reported as warnings and not registered. The database is authoritative after recruitment,
so already-registered rackets are left untouched.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from borgata.clock import now_iso
from borgata.db import ledger
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.manifest import MANIFEST_RELPATH, Manifest, ManifestError, load_manifest
from borgata.plugins.registry import Registry

ACTOR = "recruiter"
REPORT_KEY = "recruiter_last_run"


class RecruitError(Exception):
    pass


@dataclass(frozen=True)
class RecruitWarning:
    path: str
    message: str


@dataclass
class RecruitReport:
    registered: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    warnings: list[RecruitWarning] = field(default_factory=list)

    def warn(self, path: Path, message: str) -> None:
        self.warnings.append(RecruitWarning(str(path), message))


@dataclass(frozen=True)
class _Found:
    manifest: Manifest
    racket_path: Path


def recruit(conn: sqlite3.Connection, rackets_root: Path, registry: Registry) -> RecruitReport:
    if not rackets_root.is_dir():
        raise RecruitError(f"RACKETS_ROOT is not a directory: {rackets_root}")
    report = RecruitReport()
    found = _dedupe(_scan(rackets_root.resolve(), registry, report), report)
    with transaction(conn):
        _register(conn, found, report)
        _archive_missing(conn, report)
        _save_report(conn, report)
    return report


def _scan(root: Path, registry: Registry, report: RecruitReport) -> list[_Found]:
    found: list[_Found] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        manifest_path = folder / MANIFEST_RELPATH
        if not manifest_path.is_file():
            continue
        racket_path = folder.resolve()
        try:
            manifest = load_manifest(manifest_path)
        except ManifestError as exc:
            for problem in exc.problems:
                report.warn(manifest_path, problem)
            continue
        problems = _check(manifest, racket_path, registry)
        for problem in problems:
            report.warn(manifest_path, problem)
        if problems:
            continue
        if manifest.blessed:
            report.warn(manifest_path, "blessed: true ignored; Don blesses with `borgata bless`")
        found.append(_Found(manifest, racket_path))
    return found


def _check(m: Manifest, racket_path: Path, registry: Registry) -> list[str]:
    problems: list[str] = []
    if not registry.has("trades", m.trade):
        problems.append(f"trade: unknown plugin {m.trade!r} (known: {registry.names('trades')})")
    if not registry.has("fronts", m.front):
        problems.append(f"front: unknown plugin {m.front!r} (known: {registry.names('fronts')})")
    # Resolve symlinks: a racket's paths must stay inside its own folder (isolation).
    confined = [m.paths.context, m.paths.rules, m.paths.dossier, *m.old_jobs.sources]
    for rel in confined:
        if not (racket_path / rel).resolve().is_relative_to(racket_path):
            problems.append(f"path escapes the racket folder: {rel!r}")
    return problems


def _dedupe(found: list[_Found], report: RecruitReport) -> list[_Found]:
    counts = Counter(f.manifest.id for f in found)
    for f in found:
        if counts[f.manifest.id] > 1:
            report.warn(f.racket_path, f"duplicate racket id {f.manifest.id!r}; none registered")
    return [f for f in found if counts[f.manifest.id] == 1]


def _register(conn: sqlite3.Connection, found: list[_Found], report: RecruitReport) -> None:
    by_path = {r.racket_path: r.id for r in rackets_repo.list_all(conn)}
    for f in found:
        m = f.manifest
        existing = rackets_repo.get(conn, m.id)
        if existing is not None:
            if existing.racket_path != f.racket_path:
                report.warn(
                    f.racket_path,
                    f"racket id {m.id!r} is already registered at {existing.racket_path}",
                )
            elif existing.status == "archived":
                report.warn(f.racket_path, f"racket {m.id!r} reappeared but stays archived")
            else:
                report.unchanged.append(m.id)
            continue
        if f.racket_path in by_path:
            report.warn(
                f.racket_path,
                f"folder already registered as racket {by_path[f.racket_path]!r}; "
                f"id changed to {m.id!r}?",
            )
            continue
        rackets_repo.insert_from_manifest(conn, m, f.racket_path)
        ledger.write(
            conn,
            ACTOR,
            "racket_recruited",
            racket_id=m.id,
            detail={"path": str(f.racket_path), "trade": m.trade, "front": m.front},
        )
        report.registered.append(m.id)


def _archive_missing(conn: sqlite3.Connection, report: RecruitReport) -> None:
    for racket in rackets_repo.list_all(conn):
        if racket.status == "archived" or (racket.racket_path / MANIFEST_RELPATH).is_file():
            continue
        rackets_repo.set_status(conn, racket.id, "archived")
        ledger.write(
            conn,
            ACTOR,
            "racket_archived",
            racket_id=racket.id,
            detail={"reason": "manifest missing", "path": str(racket.racket_path)},
        )
        report.archived.append(racket.id)


def _save_report(conn: sqlite3.Connection, report: RecruitReport) -> None:
    """Keep the last run's warnings in family state so the Books can show them."""
    value = json.dumps({"at": now_iso(), **asdict(report)}, sort_keys=True)
    conn.execute(
        "INSERT INTO family (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (REPORT_KEY, value),
    )
    ledger.write(
        conn,
        ACTOR,
        "recruit_run",
        detail={
            "registered": len(report.registered),
            "archived": len(report.archived),
            "warnings": len(report.warnings),
        },
    )
