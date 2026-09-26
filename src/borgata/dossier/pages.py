"""Wiki pages: markdown with YAML frontmatter and [[page]] links (§7.4).

A page lives at `wiki/<name>.md`. Names are slugs with at most one folder level
(`context`, `modules/auth`). `index` and `log` are special: kept by code, no frontmatter.

    ---
    kind: module
    summary: What the auth module does and where its edges are.
    sources: [raw/spec.pdf, commit:abc123]
    updated: 2026-09-24T07:00:00.000Z
    ---
    # Auth
    Tokens come from [[modules/session]] ...
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

INDEX = "index"
LOG = "log"
SPECIAL = frozenset({INDEX, LOG})
FIELDS = ("kind", "summary", "sources", "updated")

_SEGMENT = r"[a-z0-9][a-z0-9_-]{0,63}"
_NAME = re.compile(rf"^{_SEGMENT}(/{_SEGMENT})?$")
_KIND = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_LINK = re.compile(r"\[\[([^\[\]\n]{1,200})\]\]")
_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.MULTILINE | re.DOTALL)
_HEADING = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)
_FRONT_END = re.compile(r"^(---|\.\.\.)[ \t]*$", re.MULTILINE)


def is_page_name(name: str) -> bool:
    return _NAME.match(name) is not None


def is_kind(kind: str) -> bool:
    return _KIND.match(kind) is not None


def page_path(wiki_dir: Path, name: str) -> Path:
    return wiki_dir / f"{name}.md"


def approx_tokens(text: str) -> int:
    """About four characters per token; good enough for caps and budgets."""
    return math.ceil(len(text) / 4)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def link_target(raw: str) -> str:
    """`[[modules/auth|the auth module]]` and `[[modules/auth#tokens]]` -> `modules/auth`."""
    target = raw.split("|", 1)[0].split("#", 1)[0].strip()
    return target.removesuffix(".md")


def extract_links(body: str) -> tuple[str, ...]:
    """Unique [[link]] targets in order, ignoring fenced code blocks."""
    seen: dict[str, None] = {}
    for match in _LINK.finditer(_FENCE.sub("", body)):
        target = link_target(match.group(1))
        if target:
            seen.setdefault(target, None)
    return tuple(seen)


def split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """(frontmatter or None, body, error). Never raises on bad YAML."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return None, normalized, None
    end = _FRONT_END.search(normalized, 4)
    if end is None:
        return None, normalized, "frontmatter is not closed with ---"
    body = normalized[end.end() :].removeprefix("\n")
    try:
        meta = yaml.safe_load(normalized[4 : end.start()])
    except yaml.YAMLError:
        return None, body, "frontmatter is not valid YAML"
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        return None, body, "frontmatter must be a YAML mapping"
    return {str(k): _plain(v) for k, v in meta.items()}, body, None


def _plain(value: Any) -> Any:
    """YAML turns timestamps into datetimes; keep everything as ISO strings."""
    if isinstance(value, datetime):
        value = value if value.tzinfo else value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def parse_iso(value: object) -> datetime | None:
    """An ISO-8601 date or date-time as an aware UTC datetime, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Page:
    name: str
    title: str
    meta: dict[str, Any] | None
    body: str
    text: str
    links: tuple[str, ...]
    tokens: int
    sha: str
    frontmatter_error: str | None = None

    @property
    def special(self) -> bool:
        return self.name in SPECIAL

    @property
    def kind(self) -> str | None:
        return _str(self.meta, "kind")

    @property
    def summary(self) -> str | None:
        return _str(self.meta, "summary")

    @property
    def updated(self) -> str | None:
        return _str(self.meta, "updated")

    @property
    def sources(self) -> tuple[str, ...]:
        value = (self.meta or {}).get("sources")
        if isinstance(value, str):
            return (value,)
        if isinstance(value, list):
            return tuple(str(v) for v in value if v is not None)
        return ()


def _str(meta: dict[str, Any] | None, key: str) -> str | None:
    value = (meta or {}).get(key)
    return str(value).strip() if value is not None and str(value).strip() else None


def parse_page(name: str, text: str) -> Page:
    meta, body, error = split_frontmatter(text)
    heading = _HEADING.search(body)
    return Page(
        name=name,
        title=heading.group(1).strip() if heading else name,
        meta=meta,
        body=body,
        text=text,
        links=extract_links(body),
        tokens=approx_tokens(text),
        sha=sha(text),
        frontmatter_error=error,
    )


def frontmatter_problems(page: Page) -> list[str]:
    """What is missing or invalid in a (non-special) page's frontmatter."""
    if page.special:
        return []
    if page.frontmatter_error:
        return [page.frontmatter_error]
    if page.meta is None:
        return ["no frontmatter (want kind, summary, sources, updated)"]
    problems = [f"missing {key}" for key in FIELDS if key not in page.meta]
    if "kind" in page.meta and not (page.kind and is_kind(page.kind)):
        problems.append("kind must be a short lowercase word")
    if "summary" in page.meta and not page.summary:
        problems.append("summary is empty")
    if "sources" in page.meta and not page.sources:
        problems.append("sources is empty")
    if "updated" in page.meta and parse_iso(page.updated) is None:
        problems.append("updated is not an ISO-8601 date or time")
    return problems


def render(meta: dict[str, Any], body: str) -> str:
    """Frontmatter in the canonical field order, then the body."""
    ordered = {k: meta[k] for k in FIELDS if k in meta}
    ordered.update({k: v for k, v in meta.items() if k not in ordered})
    front = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, width=1000)
    return f"---\n{front}---\n{body.lstrip(chr(10))}"


def iter_page_files(wiki_dir: Path) -> Iterator[tuple[str, Path]]:
    """(page name, path) for every page file, top level and one folder down, sorted.

    Hidden files and folders are skipped, as are symlinks and names that aren't slugs.
    """
    if not wiki_dir.is_dir():
        return
    candidates = [*wiki_dir.glob("*.md"), *wiki_dir.glob("*/*.md")]
    for path in sorted(candidates):
        rel = path.relative_to(wiki_dir).with_suffix("").as_posix()
        if path.is_symlink() or not path.is_file() or path.parent.is_symlink():
            continue
        if rel in SPECIAL or is_page_name(rel):
            yield rel, path


def read_pages(wiki_dir: Path) -> dict[str, Page]:
    return {
        name: parse_page(name, path.read_text(errors="replace"))
        for name, path in iter_page_files(wiki_dir)
    }
