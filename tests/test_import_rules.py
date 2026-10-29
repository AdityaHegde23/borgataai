"""Architecture rules enforced as tests (CLAUDE.md hard rules, docs/PROJECT.md §15)."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
PKG = SRC / "borgata"

LLM_LIBS = ("langchain", "langgraph", "ollama", "anthropic", "openai", "langchain_ollama")
NO_LLM_ROOTS = (PKG / "underboss" / "engine", PKG / "lookout.py")
PLUGIN_PACKAGES = ("borgata.trades", "borgata.crews", "borgata.fronts", "borgata.wire")


def _module_name(path: Path, src: Path = SRC) -> str:
    parts = list(path.relative_to(src).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _module_path(name: str, src: Path) -> Path | None:
    base = src.joinpath(*name.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def imports_of(path: Path, src: Path = SRC) -> set[str]:
    """Absolute names of every module `path` imports, at any nesting level."""
    tree = ast.parse(path.read_text(), filename=str(path))
    package = _module_name(path, src)
    if path.name != "__init__.py":
        package = package.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and _is_dynamic_import(node):
            arg = node.args[0] if node.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.add(arg.value)
    return found


def _is_dynamic_import(node: ast.Call) -> bool:
    f = node.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
    return name in {"import_module", "__import__"}


def transitive_imports(path: Path, src: Path) -> dict[str, Path]:
    """Every module reachable from `path` through borgata-internal imports -> importing file."""
    seen: dict[str, Path] = {}
    stack = [path]
    visited: set[Path] = set()
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        for name in imports_of(current, src):
            seen.setdefault(name, current)
            if name.startswith("borgata"):
                target = _module_path(name, src)
                if target is not None:
                    stack.append(target)
    return seen


def _py_files(root: Path) -> list[Path]:
    return [root] if root.is_file() else sorted(root.rglob("*.py"))


def _is_llm(name: str) -> bool:
    top = name.split(".")[0]
    return any(top == lib or top.startswith(lib + "_") for lib in LLM_LIBS)


def llm_violations(roots: tuple[Path, ...], src: Path = SRC) -> list[str]:
    out: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for file in _py_files(root):
            for name, via in transitive_imports(file, src).items():
                if _is_llm(name):
                    out.append(f"{file.relative_to(src)} -> {name} (via {via.relative_to(src)})")
    return out


def test_engine_package_exists() -> None:
    # Guard against the no-LLM test passing vacuously because the path moved.
    assert (PKG / "underboss" / "engine" / "__init__.py").is_file()


def test_engine_and_lookout_never_import_llm_libraries() -> None:
    assert llm_violations(NO_LLM_ROOTS) == []


def test_llm_checker_catches_direct_and_transitive_imports(tmp_path: Path) -> None:
    fake_src = tmp_path / "src"
    pkg = fake_src / "borgata"
    (pkg / "engine").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "engine" / "__init__.py").write_text("")
    (pkg / "engine" / "direct.py").write_text("from langgraph.graph import StateGraph\n")
    (pkg / "engine" / "indirect.py").write_text("from ..helper import x\n")
    (pkg / "helper.py").write_text("def f():\n    import anthropic\n")
    (pkg / "engine" / "dynamic.py").write_text(
        "import importlib\nimportlib.import_module('ollama')\n"
    )
    (pkg / "engine" / "clean.py").write_text("import sqlite3\n")
    joined = "\n".join(llm_violations((pkg / "engine",), fake_src))
    assert "direct.py -> langgraph" in joined
    assert "indirect.py -> anthropic" in joined
    assert "dynamic.py -> ollama" in joined
    assert "clean.py" not in joined


# The Wire's sender is a library the engine and Lookout use (§4); its channels are plugins.
PLUGIN_EXEMPT = ("borgata.wire.sender",)


def _in_plugin_package(name: str) -> bool:
    if any(name == e or name.startswith(e + ".") for e in PLUGIN_EXEMPT):
        return False
    return any(name == p or name.startswith(p + ".") for p in PLUGIN_PACKAGES)


def test_core_never_imports_concrete_plugins() -> None:
    """Only plugin packages themselves import plugin modules; the registry uses dotted strings."""
    violations: list[str] = []
    for file in _py_files(PKG):
        if _in_plugin_package(_module_name(file)):
            continue
        for name in imports_of(file):
            if _in_plugin_package(name):
                violations.append(f"{file.relative_to(SRC)} imports {name}")
    assert violations == []


def test_direction_checker_sees_absolute_and_relative_plugin_imports(tmp_path: Path) -> None:
    pkg = tmp_path / "borgata" / "capo"
    pkg.mkdir(parents=True)
    bad = pkg / "dispatcher.py"
    bad.write_text("from borgata.crews.claude import ClaudeCrew\nfrom ..fronts import github\n")
    names = imports_of(bad, tmp_path)
    assert any(_in_plugin_package(n) and n.startswith("borgata.crews") for n in names)
    assert any(_in_plugin_package(n) and n.startswith("borgata.fronts") for n in names)


# Jimmy (docs/jimmy/README.md) sits beside the family. Only these doors lead into him.
JIMMY = "borgata.audience"
JIMMY_DOORS = ("borgata.cli_audience", "borgata.agent_mcp", "borgata.books.routes.jimmy")


def test_only_jimmys_doors_import_jimmy() -> None:
    violations: list[str] = []
    for file in _py_files(PKG):
        name = _module_name(file)
        if name == JIMMY or name.startswith(JIMMY + ".") or name in JIMMY_DOORS:
            continue
        for imported in imports_of(file):
            if imported == JIMMY or imported.startswith(JIMMY + "."):
                violations.append(f"{file.relative_to(SRC)} imports {imported}")
    assert violations == []


def test_cli_startup_does_not_load_llm_libraries() -> None:
    """`borgata underboss run` goes through the CLI; importing it must not pull LangChain."""
    import subprocess
    import sys

    code = (
        "import sys, borgata.cli\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "('langchain', 'langchain_core', 'langgraph', 'ollama', 'anthropic', "
        "'langchain_ollama', 'langchain_anthropic')]\n"
        "print(','.join(bad))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""
