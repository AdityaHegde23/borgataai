"""Browse and edit a racket's dossier wiki (`<dossier>/wiki/*.md`, §7.4) on the Books.

Pages render as markdown (raw HTML off) with `[[page]]` and `[[page|label]]` links turned
into Books links. Backlinks are found by scanning the other pages, so this works without
the derived dossier index. Page names are plain slugs; nothing outside wiki/ is reachable.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml
from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict

from borgata.vetting.omerta import is_clean

PAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
PAGE_MAX_BYTES = 1024 * 1024
WIKILINK = re.compile(r"\[\[([^\[\]\n]+?)\]\]")
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?", re.DOTALL)


class WikiError(Exception):
    pass


@dataclass(frozen=True)
class Page:
    name: str
    text: str  # the file as stored, frontmatter included
    body_html: str
    meta: dict[str, Any] = field(default_factory=dict)
    links: list[str] = field(default_factory=list)
    backlinks: list[str] = field(default_factory=list)


def wiki_dir(dossier_path: Path) -> Path:
    return dossier_path / "wiki"


def check_page_name(name: str) -> str:
    if not PAGE_NAME.match(name):
        raise WikiError(f"bad page name {name!r}: letters, digits, '-' and '_' only")
    return name


def page_path(dossier_path: Path, name: str) -> Path:
    return wiki_dir(dossier_path) / f"{check_page_name(name)}.md"


def list_pages(dossier_path: Path) -> list[str]:
    folder = wiki_dir(dossier_path)
    if not folder.is_dir():
        return []
    names = [p.stem for p in folder.glob("*.md") if p.is_file() and PAGE_NAME.match(p.stem)]
    return sorted(names, key=str.lower)


def link_target(inner: str) -> tuple[str, str]:
    """`page|label` or `page#section` or `page.md` -> (page name, label)."""
    target, _, label = inner.partition("|")
    target = target.split("#", 1)[0].strip().removesuffix(".md")
    return target, (label.strip() or inner.split("|", 1)[0].strip())


def links_in(text: str) -> list[str]:
    """Distinct valid page names linked from `text`, in order of appearance."""
    names = (link_target(m.group(1))[0] for m in WIKILINK.finditer(text))
    return list(dict.fromkeys(n for n in names if PAGE_NAME.match(n)))


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER.match(text)
    if match is None:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return {}, text
    return (meta if isinstance(meta, dict) else {}), text[match.end() :]


def read_page(dossier_path: Path, name: str, base_url: str) -> Page | None:
    path = page_path(dossier_path, name)
    if not path.is_file():
        return None
    text = path.read_text(errors="replace")
    meta, body = split_frontmatter(text)
    pages = set(list_pages(dossier_path))
    return Page(
        name=name,
        text=text,
        body_html=render(body, base_url=base_url, pages=pages),
        meta=meta,
        links=links_in(body),
        backlinks=backlinks(dossier_path, name),
    )


def backlinks(dossier_path: Path, name: str) -> list[str]:
    """Pages (other than `name`) whose text links to `name`."""
    found: list[str] = []
    for other in list_pages(dossier_path):
        if other == name:
            continue
        text = page_path(dossier_path, other).read_text(errors="replace")
        if name in links_in(text):
            found.append(other)
    return found


def write_page(dossier_path: Path, name: str, text: str) -> None:
    """Replace (or create) a page atomically. Line endings normalised to \\n."""
    path = page_path(dossier_path, name)
    data = text.replace("\r\n", "\n").encode()
    if len(data) > PAGE_MAX_BYTES:
        raise WikiError("page is larger than 1 MB; split it")
    if not is_clean(text):  # no secrets in dossiers, whoever writes them (§14)
        raise WikiError("the page failed the Omertà secret scan (or the scan couldn't run)")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".edit-", suffix=".md")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- markdown ---------------------------------------------------------------------------


def render(body: str, *, base_url: str, pages: set[str]) -> str:
    """Markdown to HTML; `[[page]]` links point at `<base_url>/<page>`."""
    return _md().render(body, {"wiki_base": base_url, "wiki_pages": pages})


def _md() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    md.inline.ruler.before("link", "wikilink", _wikilink_rule)
    md.add_render_rule("wikilink", _render_wikilink)
    return md


def _wikilink_rule(state: StateInline, silent: bool) -> bool:
    match = WIKILINK.match(state.src, state.pos)
    if match is None:
        return False
    target, label = link_target(match.group(1))
    if not PAGE_NAME.match(target):
        return False
    if not silent:
        token = state.push("wikilink", "a", 0)
        token.meta = {"target": target, "label": label}
    state.pos = match.end()
    return True


def _render_wikilink(
    self: RendererHTML, tokens: list[Token], idx: int, options: OptionsDict, env: EnvType
) -> str:
    target: str = tokens[idx].meta["target"]
    label: str = tokens[idx].meta["label"]
    exists = target in env.get("wiki_pages", set())
    css = "wikilink" if exists else "wikilink missing"
    href = f"{env.get('wiki_base', '')}/{quote(target)}"
    return f'<a class="{css}" href="{escape(href)}">{escape(label)}</a>'
