"""Read tools: the dossier (wiki, raw sources, facts) and the racket repo, read-only."""

from __future__ import annotations

import subprocess
from typing import Any

from pydantic import BaseModel, Field

from borgata.consigliere import guards
from borgata.consigliere.context import TickContext
from borgata.consigliere.tools.base import NoArgs, Tool, as_text

_READ_CAP = 12_000


class Search(BaseModel):
    query: str = Field(max_length=300)


def search_dossier(ctx: TickContext, a: Search) -> str:
    hits = ctx.dossier.search(a.query)
    return as_text(
        [
            {"page": h.page, "title": h.title, "summary": h.summary, "snippet": h.snippet}
            for h in hits
        ]
        or "no matching pages"
    )


class Page(BaseModel):
    page: str


def read_page(ctx: TickContext, a: Page) -> str:
    return ctx.dossier.read_page(a.page).text


def page_neighbors(ctx: TickContext, a: Page) -> str:
    n = ctx.dossier.neighbors(a.page)
    return as_text({"links": n.links, "backlinks": n.backlinks, "missing": n.missing})


def list_raw(ctx: TickContext, a: NoArgs) -> str:
    files = ctx.dossier.list_raw()
    return as_text(
        [{"file": f.name, "size": f.size, "format": f.format} for f in files if not f.placeholder]
        or "no raw sources yet"
    )


class ReadRaw(BaseModel):
    file: str
    start_line: int = Field(1, ge=1)
    max_lines: int = Field(200, ge=1, le=400)


def read_raw(ctx: TickContext, a: ReadRaw) -> str:
    r = ctx.dossier.read_raw(a.file, a.start_line, a.max_lines)
    more = f"\n[... lines {r.end_line + 1}–{r.total_lines} remain]" if r.more else ""
    return r.text + more


class Fact(BaseModel):
    key: str


def read_fact(ctx: TickContext, a: Fact) -> str:
    value: Any = ctx.dossier.read_fact(guards.fact_key(a.key))
    return as_text(value if value is not None else "no such fact")


class ReadRepo(BaseModel):
    path: str = Field(description="Path relative to the repo root; a folder lists its files")
    start_line: int = Field(1, ge=1)
    max_lines: int = Field(200, ge=1, le=500)


def _base(ctx: TickContext) -> str:
    return str(ctx.racket.settings.get("git", {}).get("base_branch", "main"))


def _git(ctx: TickContext, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(ctx.racket.racket_path), *args],
        capture_output=True,
        text=True,
        timeout=30,
        errors="replace",
    )


def read_repo(ctx: TickContext, a: ReadRepo) -> str:
    """Read the base branch as committed (never Don's working copy, never outside the repo)."""
    path = guards.repo_path(a.path)
    ref = f"{_base(ctx)}:{'' if path == '.' else path}"
    kind = _git(ctx, "cat-file", "-t", ref)
    if kind.returncode != 0:
        return f"not found on {_base(ctx)}: {path}"
    if kind.stdout.strip() == "tree":
        listing = _git(ctx, "ls-tree", "--name-only", ref).stdout.splitlines()
        return as_text(listing[:500])
    text = _git(ctx, "show", ref).stdout
    lines = text.splitlines()[a.start_line - 1 : a.start_line - 1 + a.max_lines]
    out = "\n".join(lines)[:_READ_CAP]
    total = text.count("\n") + 1
    return out + (f"\n[... {total} lines total]" if total > a.start_line - 1 + a.max_lines else "")


class GrepRepo(BaseModel):
    pattern: str = Field(max_length=200, description="Extended regex")
    max_results: int = Field(50, ge=1, le=200)


def grep_repo(ctx: TickContext, a: GrepRepo) -> str:
    out = _git(ctx, "grep", "-n", "-I", "-E", "--max-count", "5", "-e", a.pattern, _base(ctx))
    prefix = _base(ctx) + ":"
    lines = [line.removeprefix(prefix) for line in out.stdout.splitlines()][: a.max_results]
    return "\n".join(lines)[:_READ_CAP] or "no matches"


class OldJobsQuery(BaseModel):
    query: str = Field(max_length=300, description="What the job is about")


def search_old_jobs(ctx: TickContext, a: OldJobsQuery) -> str:
    """The closest past changes in this racket's history (§12)."""
    from borgata.consigliere.oldjobs import embedder, search

    results = search(ctx, a.query, embedder=embedder(ctx))
    return as_text(
        [
            {
                "sha": r.sha[:12],
                "subject": r.subject,
                "files": list(r.files)[:10],
                "score": round(r.score, 2),
            }
            for r in results
        ]
        or "no similar past changes"
    )


TOOLS = [
    Tool("search_dossier", "Search the racket's wiki (full text).", Search, search_dossier),
    Tool("read_page", "Read one wiki page.", Page, read_page),
    Tool("page_neighbors", "Links and backlinks of a wiki page.", Page, page_neighbors),
    Tool("list_raw", "List Don's raw source documents.", NoArgs, list_raw),
    Tool("read_raw", "Read part of a raw source document as text.", ReadRaw, read_raw),
    Tool("read_fact", "Read a structured fact.", Fact, read_fact),
    Tool(
        "read_repo", "Read a file or list a folder of the repo (base branch).", ReadRepo, read_repo
    ),
    Tool("grep_repo", "Search the repo (base branch) with a regex.", GrepRepo, grep_repo),
    Tool(
        "search_old_jobs",
        "Past commits most like this work (to match their style).",
        OldJobsQuery,
        search_old_jobs,
    ),
]
