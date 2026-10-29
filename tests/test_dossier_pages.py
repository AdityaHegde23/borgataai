from __future__ import annotations

from pathlib import Path

import pytest

from borgata.dossier import UNDERBOSS, create_skeleton, dossier_dir, lint_family_key
from borgata.dossier.namespace import DossierError, check_namespace, racket_id_of
from borgata.dossier.pages import (
    frontmatter_problems,
    is_page_name,
    iter_page_files,
    parse_page,
    render,
)

PAGE = """---
kind: module
summary: The auth module.
sources: [raw/spec.md, "commit:abc"]
updated: 2026-09-24T07:00:00.000Z
---
# Auth

Tokens come from [[modules/session]] and [[context|the context]], see [[glossary#tokens]].

```
[[not-a-link]]
```
Again [[modules/session]].
"""


def test_parse_page_reads_frontmatter_title_links_and_tokens() -> None:
    page = parse_page("modules/auth", PAGE)
    assert page.title == "Auth"
    assert page.kind == "module"
    assert page.summary == "The auth module."
    assert page.sources == ("raw/spec.md", "commit:abc")
    assert page.updated == "2026-09-24T07:00:00.000Z"  # YAML datetime normalized back
    assert page.links == ("modules/session", "context", "glossary")  # unique, no code fences
    assert page.tokens == -(-len(PAGE) // 4)
    assert frontmatter_problems(page) == []


def test_title_falls_back_to_the_name_and_special_pages_need_no_frontmatter() -> None:
    assert parse_page("notes", "just text\n").title == "notes"
    assert frontmatter_problems(parse_page("index", "# Index\n")) == []
    assert frontmatter_problems(parse_page("notes", "just text\n")) != []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("---\nkind: [unclosed\n---\nbody", "not valid YAML"),
        ("---\n- a list\n---\nbody", "mapping"),
        ("---\nkind: x\n", "not closed"),
        ("---\nkind: module\nsummary: s\nsources: []\nupdated: 2026-01-01\n---\n", "sources"),
        ("---\nkind: module\nsummary: s\nsources: [a]\nupdated: soon\n---\n", "updated"),
        ("---\nkind: Big Kind\nsummary: s\nsources: [a]\nupdated: 2026-01-01\n---\n", "kind"),
        ("---\nsummary: s\n---\n", "missing kind"),
    ],
)
def test_bad_frontmatter_is_reported_not_raised(text: str, problem: str) -> None:
    problems = frontmatter_problems(parse_page("p", text))
    assert any(problem in p for p in problems), problems


def test_render_puts_fields_in_canonical_order() -> None:
    text = render({"updated": "u", "sources": ["s"], "kind": "k", "summary": "m"}, "\n# T\n")
    assert text == "---\nkind: k\nsummary: m\nsources:\n- s\nupdated: u\n---\n# T\n"


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("context", True),
        ("modules/auth", True),
        ("a-b_c1", True),
        ("a/b/c", False),
        ("../x", False),
        ("/etc/passwd", False),
        ("Context", False),
        ("racket:other", False),
        (".hidden", False),
        ("", False),
    ],
)
def test_page_names_are_slugs_with_one_folder(name: str, ok: bool) -> None:
    assert is_page_name(name) is ok


def test_iter_page_files_skips_hidden_symlinks_and_bad_names(tmp_path: Path) -> None:
    wiki = tmp_path / "wiki"
    (wiki / "modules").mkdir(parents=True)
    for rel in ("index.md", "a.md", "modules/b.md", ".hidden.md", "Bad Name.md"):
        (wiki / rel).write_text("x")
    (wiki / "link.md").symlink_to(wiki / "a.md")
    assert [n for n, _ in iter_page_files(wiki)] == ["a", "index", "modules/b"]


def test_namespaces_and_family_keys() -> None:
    assert racket_id_of("racket:demo") == "demo"
    assert racket_id_of(UNDERBOSS) is None
    assert lint_family_key("racket:demo") == "dossier_lint:demo"
    assert lint_family_key(UNDERBOSS) == "dossier_lint:underboss"
    assert racket_id_of("notebook") is None
    assert lint_family_key("notebook") == "dossier_lint:notebook"
    for bad in ("racket:", "racket:../x", "demo", "racket:A"):
        with pytest.raises(DossierError):
            check_namespace(bad)


def test_skeleton_api_is_unchanged(tmp_path: Path) -> None:
    path = dossier_dir(tmp_path, "demo")
    create_skeleton(path, created_by="test")
    assert (path / "wiki" / "index.md").is_file() and (path / "raw" / "README.md").is_file()
    with pytest.raises(ValueError):
        dossier_dir(tmp_path, "../escape")
