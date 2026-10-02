"""The Recruiter: enlists the rackets Don adds, and archives ones that vanish (§8.7).

Deterministic, no LLM. Don adds a racket by giving its path (on the Books or with
`borgata enlist`). `survey` inspects the repo and drafts the racket's fields; Don reviews
them; `enlist` validates and registers the racket, **always unblessed**, and creates its
dossier folder. Nothing is written into the racket repo. The daily `check_rackets` archives
rackets whose folder or git repo is gone (never deletes them).
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from borgata.db import ledger
from borgata.db import rackets as rackets_repo
from borgata.db.tx import transaction
from borgata.dossier import create_skeleton
from borgata.dossier.store import hide_from_git, racket_dir
from borgata.manifest import (
    MANIFEST_RELPATH,
    Manifest,
    ManifestError,
    load_manifest,
    problems_of,
)
from borgata.models import Job, Racket
from borgata.plugins.registry import Registry

ACTOR = "recruiter"
# `underboss` names the Underboss's own dossier folder and namespace.
RESERVED_IDS = frozenset({"underboss", "family", "books"})

_FRONT_HOSTS = {
    "github.com": "github",
    "dev.azure.com": "azure_devops",
    "visualstudio.com": "azure_devops",
}


class EnlistError(Exception):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


@dataclass
class Draft:
    """What `survey` found: suggested racket fields for Don to confirm or change."""

    racket_path: Path
    fields: dict[str, Any]
    notes: list[str] = field(default_factory=list)  # e.g. "no git remote: pick a front"
    from_manifest: bool = False
    needs_git: bool = False  # a plain folder: git is set up only if Don asks (init_git)
    detected_front: str | None = None  # the origin's host; a hint only, never the default


def survey(path: Path) -> Draft:
    """Inspect a repo and draft its racket fields. Raises EnlistError if it isn't a git repo."""
    racket_path = path.expanduser().resolve()
    if not racket_path.is_dir():
        raise EnlistError([f"not a folder: {racket_path}"])
    toplevel = _git(racket_path, "rev-parse", "--show-toplevel")
    if (problem := _read_only(racket_path, is_repo=toplevel is not None)) is not None:
        raise EnlistError([problem])
    if toplevel is None:
        # A plain folder is fine: Capos need git for their isolated branches, so Borgata
        # sets it up at enlist — but only when Don ticks "initialise git" (D-030).
        fields: dict[str, Any] = {
            "id": _slug(racket_path.name),
            "name": racket_path.name,
            "trade": _guess_trade(racket_path),
            "front": "local",
            "git": {"base_branch": "main"},
        }
        return Draft(
            racket_path,
            fields,
            [
                "not a git repository yet: Borgata will initialise "
                "git here (main branch, first commit) if you ask"
            ],
            needs_git=True,
        )
    if Path(toplevel).resolve() != racket_path:
        raise EnlistError([f"not the repository root; use {toplevel}"])

    manifest_path = racket_path / MANIFEST_RELPATH
    if manifest_path.is_file():
        try:
            m = load_manifest(manifest_path)
        except ManifestError as exc:
            raise EnlistError([f"{MANIFEST_RELPATH}: {p}" for p in exc.problems]) from exc
        fields = m.model_dump(mode="json", exclude_none=True)
        return Draft(racket_path, fields, from_manifest=True)

    # Nothing is pushed until Don says the racket is ready (D-035): every new racket starts
    # on the local front, and the detected host is only a hint for later.
    notes: list[str] = []
    remote = _git(racket_path, "remote", "get-url", "origin")
    host = _front_from_remote(remote) if remote else None
    if host is not None:
        notes.append(
            f"origin is on {host}: work stays on this machine (local front) until you pick "
            f"{host} here or later in Settings — then Borgata pushes job branches and opens PRs"
        )
    elif remote:
        notes.append("origin is on a git host Borgata doesn't know: work stays local")
    else:
        notes.append("no remote: work is reviewed and merged here in the Books (local front)")
    front = "local"
    fields: dict[str, Any] = {
        "id": _slug(racket_path.name),
        "name": racket_path.name,
        "trade": _guess_trade(racket_path),
        "git": {"base_branch": _base_branch(racket_path)},
    }
    fields["front"] = front
    return Draft(racket_path, fields, notes, detected_front=host)


def enlist(
    conn: sqlite3.Connection,
    draft: Draft,
    registry: Registry,
    *,
    actor: str = "don",
    init_git: bool = False,
) -> Racket:
    """Validate the (possibly edited) draft and register the racket unblessed."""
    if draft.needs_git and not init_git:
        raise EnlistError(
            [
                "this folder isn't a git repository: tick 'initialise git' "
                "(Capos work on isolated git branches)"
            ]
        )
    try:
        m = Manifest.model_validate(draft.fields)
    except ValidationError as exc:
        raise EnlistError(problems_of(exc)) from exc
    problems = _check_plugins(m, registry) + _check_confined(m, draft.racket_path)
    if m.id in RESERVED_IDS:
        problems.append(f"id: {m.id!r} is reserved")
    if problems:
        raise EnlistError(problems)

    dossier = racket_dir(draft.racket_path)  # its knowledge lives in the racket (D-037)
    if draft.needs_git:
        _check_free(conn, m.id, draft.racket_path)  # before touching the folder
        _init_repo(draft.racket_path, m.git.base_branch)
    with transaction(conn):
        _check_free(conn, m.id, draft.racket_path)
        rackets_repo.insert_from_manifest(conn, m, draft.racket_path, dossier)
        default = conn.execute(
            "SELECT value FROM family WHERE key = 'default_consigliere_crew'"
        ).fetchone()
        if default and default[0] in ("local", "claude") and not draft.from_manifest:
            conn.execute(  # the Family setting for new projects (D-049)
                "UPDATE rackets SET consigliere_crew = ? WHERE id = ?", (default[0], m.id)
            )
        ledger.write(
            conn,
            actor,
            "racket_enlisted",
            racket_id=m.id,
            detail={
                "path": str(draft.racket_path),
                "trade": m.trade,
                "front": m.front,
                "from_manifest": draft.from_manifest,
                "blessed_in_manifest_ignored": m.blessed,
            },
        )
        create_skeleton(dossier, created_by=ACTOR)
        hide_from_git(dossier)
    racket = rackets_repo.get(conn, m.id)
    assert racket is not None
    return racket


ONBOARDING_TITLE = "Onboarding: learn this racket and build its wiki"
ONBOARDING_BRIEF = """Learn this racket by yourself and build its wiki. Don doesn't need to do
anything for this job.

1. Survey the repo (read_repo, grep_repo) and every document in raw/ (list_raw, read_raw).
2. Write what you found with update_page: `context` (what the racket is for: business, users,
   goals, constraints), `architecture` (main parts and how they fit), `glossary` (domain
   terms), plus one page per important module or flow. Cite sources on every page. If the
   repo is new or nearly empty, write only what the files say; don't invent anything.
3. Put anything you couldn't work out on a `questions` page.
4. Only if some of those questions really need Don (a fact no file tells you, that changes
   how work should be done), ask them in ONE call_sitdown: a short numbered list, with
   job_id set to this job. It doesn't pause you. Never ask what the project is for, who it
   serves or what to build first: Don adds tasks himself when he is ready.
5. Kick up `done` for this job when the wiki covers what exists. No Capo is needed."""


def is_onboarding(job: Job) -> bool:
    """The job Borgata creates itself on first bless (D-038)."""
    return job.title == ONBOARDING_TITLE


def onboarding_job(conn: sqlite3.Connection, racket_id: str) -> str | None:
    """On first bless the Consigliere's first job is onboarding (§8.7 step 6). Idempotent."""
    exists = conn.execute(
        "SELECT id FROM jobs WHERE racket_id = ? AND title = ?", (racket_id, ONBOARDING_TITLE)
    ).fetchone()
    if exists:
        return None
    from borgata.db import jobs as jobs_repo
    from borgata.db import whispers

    job = jobs_repo.create(
        conn,
        racket_id,
        ONBOARDING_TITLE,
        description=ONBOARDING_BRIEF,
        source="consigliere",
        priority=1,
    )
    jobs_repo.set_status(conn, job.id, "ready")
    whispers.add(conn, "job_added", racket_id=racket_id, job_id=job.id)
    ledger.write(conn, ACTOR, "onboarding_job", racket_id=racket_id, job_id=job.id)
    return job.id


def check_rackets(conn: sqlite3.Connection) -> list[str]:
    """Archive rackets whose folder or git repo is gone. Returns the archived ids."""
    archived: list[str] = []
    with transaction(conn):
        for racket in rackets_repo.list_all(conn):
            if racket.status == "archived" or (racket.racket_path / ".git").exists():
                continue
            rackets_repo.set_status(conn, racket.id, "archived")
            ledger.write(
                conn,
                ACTOR,
                "racket_archived",
                racket_id=racket.id,
                detail={"reason": "folder or git repo missing", "path": str(racket.racket_path)},
            )
            archived.append(racket.id)
        ledger.write(conn, ACTOR, "recruit_check", detail={"archived": len(archived)})
    return archived


def _check_plugins(m: Manifest, registry: Registry) -> list[str]:
    problems: list[str] = []
    if not registry.has("trades", m.trade):
        problems.append(f"trade: unknown plugin {m.trade!r} (known: {registry.names('trades')})")
    if not registry.has("fronts", m.front):
        problems.append(f"front: unknown plugin {m.front!r} (known: {registry.names('fronts')})")
    return problems


def _check_confined(m: Manifest, racket_path: Path) -> list[str]:
    """Resolve symlinks: a racket's paths must stay inside its own folder (isolation)."""
    return [
        f"path escapes the racket folder: {rel!r}"
        for rel in [m.paths.context, m.paths.rules, *m.old_jobs.sources]
        if not (racket_path / rel).resolve().is_relative_to(racket_path)
    ]


def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _front_from_remote(url: str | None) -> str | None:
    if not url:
        return None
    host = re.sub(r"^[a-z+]+://([^@/]+@)?|^[^@]+@", "", url).split("/")[0].split(":")[0]
    for suffix, front in _FRONT_HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return front
    return None


def _base_branch(repo: Path) -> str:
    head = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head:
        return head.removeprefix("origin/")
    return _git(repo, "branch", "--show-current") or "main"


_GITIGNORE = """# Added by Borgata when it initialised git here. Keep secrets and bulky files out.
.env
.env.*
*.pem
*.key
.DS_Store
node_modules/
.venv/
venv/
__pycache__/
dist/
build/
"""


def _check_free(conn: sqlite3.Connection, racket_id: str, racket_path: Path) -> None:
    existing = rackets_repo.get(conn, racket_id)
    if existing is not None:
        raise EnlistError([f"racket id {racket_id!r} is taken ({existing.status})"])
    for r in rackets_repo.list_all(conn):
        if r.racket_path == racket_path:
            raise EnlistError([f"this folder is already racket {r.id!r}"])


def _read_only(path: Path, *, is_repo: bool) -> str | None:
    """Capos need to create branches (and Borgata may need `git init`): the folder, or its
    .git, must be writable. Read-only copies (zip extracts, shared drives) are common."""
    target = path / ".git" if is_repo and (path / ".git").is_dir() else path
    if os.access(target, os.W_OK):
        return None
    return (
        f"{target} is read-only, so Borgata can't "
        f"{'create branches in it' if is_repo else 'set up git there'}. "
        f"Make it writable (Finder → Get Info → Sharing & Permissions, or "
        f"`chmod -R u+w '{path}'`) and survey again."
    )


def _init_repo(path: Path, base: str) -> None:
    """`git init` a plain folder with a first commit of what's there (secrets and bulky
    folders ignored), so Capos can branch from it. Only at Don's request (D-030)."""
    if not (path / ".gitignore").exists():
        try:
            (path / ".gitignore").write_text(_GITIGNORE)
        except OSError as exc:
            raise EnlistError([f"can't write .gitignore: {exc}"]) from exc
    who = ["-c", "user.name=Don", "-c", "user.email=don@localhost"]
    has_identity = _git(path, "config", "user.email") is not None

    def run(*args: str) -> None:
        try:
            out = subprocess.run(
                ["git", "-C", str(path), *(() if has_identity else who), *args],
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise EnlistError([f"git {args[0]} failed: {exc}"]) from exc
        if out.returncode != 0:
            raise EnlistError([f"git {args[0]} failed: {out.stderr.strip()[:300]}"])

    run("init", "-q", "-b", base)
    has_identity = has_identity or _git(path, "config", "user.email") is not None
    run("add", "-A")
    run("commit", "-q", "--allow-empty", "-m", "chore: start tracking with git (Borgata)")


def _guess_trade(path: Path) -> str:
    if (path / "pyproject.toml").is_file() or (path / "requirements.txt").is_file():
        return "python"
    if (path / "package.json").is_file():
        return "web"
    return "generic"


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64]
    return slug or "racket"
