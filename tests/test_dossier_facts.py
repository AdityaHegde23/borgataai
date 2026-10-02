from __future__ import annotations

import sqlite3

import pytest

from borgata.dossier.facts import read_fact, read_facts, set_fact
from borgata.dossier.namespace import DossierError
from tests.dossier_helpers import NS, ledger_actions, no_secrets

pytestmark = pytest.mark.usefixtures("dossier_store")


def _set(db: sqlite3.Connection, key: str, value: object, namespace: str = NS) -> None:
    set_fact(db, namespace, key, value, scanner=no_secrets, actor="consigliere:demo")


def test_set_read_overwrite_and_clear(db: sqlite3.Connection) -> None:
    assert read_fact(db, NS, "focus") is None
    _set(db, "focus", {"job": "j1", "why": "deadline"})
    _set(db, "focus", {"job": "j2"})
    _set(db, "blockers", ["ci red"])
    assert read_fact(db, NS, "focus") == {"job": "j2"}
    assert read_facts(db, NS) == {"blockers": ["ci red"], "focus": {"job": "j2"}}
    _set(db, "blockers", None)
    assert read_facts(db, NS) == {"focus": {"job": "j2"}}
    assert ledger_actions(db)[-4:] == [
        "dossier_fact_set",
        "dossier_fact_set",
        "dossier_fact_set",
        "dossier_fact_cleared",
    ]


def test_facts_are_namespaced(db: sqlite3.Connection) -> None:
    _set(db, "focus", "a")
    _set(db, "focus", "b", namespace="racket:other")
    assert read_fact(db, NS, "focus") == "a"
    assert read_facts(db, "underboss") == {}


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("Bad Key", 1, "bad fact key"),
        ("../x", 1, "bad fact key"),
        ("k", {1, 2}, "must be JSON"),
        ("k", "x" * 5000, "too big"),
    ],
)
def test_fact_guards(db: sqlite3.Connection, key: str, value: object, match: str) -> None:
    with pytest.raises(DossierError, match=match):
        _set(db, key, value)


def test_facts_are_scanned(db: sqlite3.Connection) -> None:
    with pytest.raises(DossierError, match="Omertà"):
        set_fact(db, NS, "k", "tok", scanner=lambda t: ["x"] if "tok" in t else [], actor="t")
    assert read_facts(db, NS) == {}
