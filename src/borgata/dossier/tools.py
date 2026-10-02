"""The dossier toolset, bound to one namespace at construction (§7.4, §8.2.1, §8.9).

A Consigliere gets `DossierTools` for its own racket ('racket:<id>'); the Underboss agent
gets one for 'underboss'. No method takes a namespace or a filesystem path, so an agent
can't address another racket's dossier: page names are slugs, raw files are confined to
this dossier's raw/, and every query filters on the bound namespace.

Refusals raise DossierError with a message fit for the agent; the shell turns it into a
tool result. Every write, and every refused write, lands in the ledger as `actor`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from borgata.config import DossierSettings
from borgata.db import ledger
from borgata.dossier import facts as _facts
from borgata.dossier import index as _index
from borgata.dossier import lint as _lint
from borgata.dossier import raw as _raw
from borgata.dossier import search as _search
from borgata.dossier import store as _store
from borgata.dossier import write as _write
from borgata.dossier.lint import Finding
from borgata.dossier.namespace import (
    DossierError,
    Scanner,
    check_namespace,
    racket_id_of,
)
from borgata.dossier.pages import is_page_name
from borgata.dossier.raw import RawFile, RawText
from borgata.dossier.search import Neighbors, PageText, SearchHit
from borgata.dossier.write import WriteResult
from borgata.embeddings import Embedder


class DossierTools:
    """Search, read and write one dossier. Construct per tick; never share across rackets."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        namespace: str,
        dossier_dir: Path,
        scanner: Scanner,
        *,
        actor: str,
        settings: DossierSettings | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        check_namespace(namespace)
        self._conn = conn
        self._namespace = namespace
        self._dir = dossier_dir
        self._wiki = dossier_dir / "wiki"
        self._scanner = scanner
        self._actor = actor
        self._settings = settings or DossierSettings()
        self._embedder = embedder  # None: lexical only; else hybrid search and page vectors
        self._store()  # refuses a dossier folder whose index belongs to another namespace

    def _store(self) -> sqlite3.Connection:
        """The connection, with this dossier's own index.db bound as its store."""
        _store.bind(self._conn, self._dir, self._namespace)
        return self._conn

    @property
    def namespace(self) -> str:
        return self._namespace

    @property
    def embedder(self) -> Embedder | None:
        """The embedder for hybrid search, or None (lexical only)."""
        return self._embedder

    # -- query -----------------------------------------------------------------------------

    def search(self, query: str, limit: int | None = None) -> list[SearchHit]:
        """`search_dossier(query)`: BM25 (or hybrid, with an embedder) ranked pages."""
        return _search.search(
            self._store(),
            self._namespace,
            query,
            limit or self._settings.search_limit,
            embedder=self._embedder,
        )

    def read_page(self, page: str) -> PageText:
        """`read_page(page)`: one page's markdown (index and log included), size-capped."""
        return _search.read_page(self._wiki, page, max_chars=self._settings.read_max_chars)

    def neighbors(self, page: str) -> Neighbors:
        """`page_neighbors(page)`: links, backlinks and broken links."""
        return _search.neighbors(self._store(), self._namespace, page)

    def list_raw(self) -> list[RawFile]:
        """Don's raw sources in this dossier."""
        return _raw.list_raw(self._dir)

    def read_raw(self, file: str, start_line: int = 1, max_lines: int | None = None) -> RawText:
        """`read_raw(file, range?)`: a window of one raw source, converted to text."""
        return _raw.read_raw(self._dir, file, start_line, max_lines or self._settings.raw_max_lines)

    def read_fact(self, key: str) -> Any | None:
        return _facts.read_fact(self._store(), self._namespace, key)

    def read_facts(self) -> dict[str, Any]:
        return _facts.read_facts(self._store(), self._namespace)

    # -- write -----------------------------------------------------------------------------

    def update_page(
        self,
        page: str,
        content: str,
        sources: list[str],
        *,
        kind: str | None = None,
        summary: str | None = None,
    ) -> WriteResult:
        """`update_page(page, content, sources)`: write or split a page; code keeps the
        frontmatter, index.md, log.md and the derived index."""
        detail = {"page": page if is_page_name(page) else None}
        return self._guarded(
            "dossier_write_refused",
            detail,
            lambda: _write.write_page(
                self._store(),
                self._namespace,
                self._wiki,
                page,
                content,
                sources,
                scanner=self._scanner,
                actor=self._actor,
                kind=kind,
                summary=summary,
                max_chars=self._settings.page_max_chars,
                embedder=self._embedder,
            ),
        )

    def set_fact(self, key: str, value: Any) -> None:
        """`set_fact(key, value)`: a structured fact (None clears it)."""
        self._guarded(
            "dossier_fact_refused",
            {"key": key if _facts.is_key(key) else None},
            lambda: _facts.set_fact(
                self._store(), self._namespace, key, value, scanner=self._scanner, actor=self._actor
            ),
        )

    # -- upkeep (code, not the model) ------------------------------------------------------

    def lint(self) -> list[Finding]:
        """Run the code-only checks; findings are stored for the Books and ledgered."""
        return _lint.lint(
            self._store(),
            self._namespace,
            self._dir,
            actor=self._actor,
            max_chars=self._settings.page_max_chars,
        )

    def sync(self) -> list[str]:
        """Pick up hand edits (Don's) in the derived index; call at muster."""
        return _index.sync(
            self._store(), self._namespace, self._wiki, actor=self._actor, embedder=self._embedder
        )

    def rebuild(self) -> int:
        """Recreate this namespace's derived index from the files."""
        return _index.rebuild(
            self._store(), self._namespace, self._wiki, actor=self._actor, embedder=self._embedder
        )

    def _guarded[T](self, refused: str, detail: dict[str, Any], call: Callable[[], T]) -> T:
        try:
            return call()
        except DossierError:
            # The reason goes back to the agent, not the ledger: it may quote unscanned text.
            ledger.write(
                self._conn,
                self._actor,
                refused,
                racket_id=racket_id_of(self._namespace),
                detail={"namespace": self._namespace, **detail},
            )
            raise
