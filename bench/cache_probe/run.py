"""Run one calc-fix job through the logging proxy and report cache behaviour (issue #35).

Usage: python run.py LABEL [--max-requests N] [--env K=V ...] [--drop FLAG ...] [-- extra flags]

Builds the Borgata Capo launch (dispatcher._prepare + local crew), optionally tweaked, in a
throwaway git repo; saves request bodies to runs/LABEL/req/, and counts Ollama log lines.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LOG = Path("/opt/homebrew/var/log/ollama.log")
SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done", "partial", "blocked"]},
        "summary": {"type": "string"},
        "learnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "summary", "learnings"],
}
PROMPT = (
    "Job: calc.py's add() returns the difference instead of the sum. Fix add to return the "
    "sum of a and b, then commit the change with a conventional commit message."
)
ALLOW_ENV = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "TERM", "LANG", "LC_ALL", "TMPDIR")


def log_counts() -> dict[str, int]:
    text = LOG.read_text(errors="replace")
    return {
        "lines": text.count("\n"),
        "restored": text.count("restored context checkpoint"),
        "forced": text.count("forcing full prompt re-processing"),
    }


def make_repo(d: Path) -> None:
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"
    )
    (d / "README.md").write_text("# calc\n\nTiny calculator.\n")
    g = ["git", "-C", str(d)]
    subprocess.run([*g, "init", "-q", "-b", "agent/calc"], check=True)
    subprocess.run([*g, "add", "."], check=True)
    subprocess.run(
        [*g, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], check=True
    )
    subprocess.run([*g, "config", "user.name", "probe"], check=True)
    subprocess.run([*g, "config", "user.email", "probe@example.invalid"], check=True)


def build_cmd(run: Path, drop: set[str], tools_drop: set[str], extra: list[str]) -> list[str]:
    cfg = ROOT / "config" / "capo"
    tools = tomllib.loads((cfg / "tools.toml").read_text())
    allow = [a for a in tools["allow"] if a not in tools_drop]
    deny = tools["deny"]
    mcp = run / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {}}))
    dossier = run / "dossier" / "wiki"
    dossier.mkdir(parents=True, exist_ok=True)
    (dossier / "index.md").write_text("# calc racket\n\nNothing yet.\n")
    parts: list[tuple[str, list[str]]] = [
        ("-p", ["-p"]),
        ("--output-format", ["--output-format", "stream-json", "--verbose"]),
        ("--permission-mode", ["--permission-mode", "acceptEdits"]),
        ("--setting-sources", ["--setting-sources", "project"]),
        ("--strict-mcp-config", ["--strict-mcp-config", "--mcp-config", str(mcp)]),
        ("--add-dir", ["--add-dir", str(run / "dossier")]),
        ("--append-system-prompt", ["--append-system-prompt", (cfg / "system.md").read_text()]),
        ("--json-schema", ["--json-schema", json.dumps(SCHEMA)]),
        ("--allowedTools", ["--allowedTools", *allow]),
        ("--disallowedTools", ["--disallowedTools", *deny]),
        ("--model", ["--model", "qwen3.8:27b"]),
    ]
    cmd = ["claude"]
    for key, args in parts:
        if key not in drop:
            cmd += args
    return cmd + extra


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--max-requests", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--drop", action="append", default=[])
    ap.add_argument("--drop-tool", action="append", default=[])
    ap.add_argument("--fake", action="store_true", help="canned upstream instead of Ollama")
    ap.add_argument("--claude-md", action="store_true", help="give the repo a CLAUDE.md")
    ap.add_argument("extra", nargs="*")
    a = ap.parse_args()

    run = HERE / "runs" / a.label
    if run.exists():
        shutil.rmtree(run)
    req = run / "req"
    req.mkdir(parents=True)
    repo = Path(os.environ.get("PROBE_REPOS", "/tmp")) / f"cache-probe-{a.label}" / "calc"
    make_repo(repo)
    if a.claude_md:
        # A realistic first user turn: real rackets carry a CLAUDE.md (and the contract).
        (repo / "CLAUDE.md").write_text((ROOT / "CLAUDE.md").read_text())
    cmd = build_cmd(run, set(a.drop), set(a.drop_tool), a.extra)
    env = {k: os.environ[k] for k in ALLOW_ENV if k in os.environ}
    env |= {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:" + ("11436" if a.fake else "11435"),
        "ANTHROPIC_AUTH_TOKEN": "ollama",
        "ANTHROPIC_API_KEY": "",
    }
    for kv in a.env:
        k, _, v = kv.partition("=")
        env[k] = v
    (run / "cmd.json").write_text(
        json.dumps(
            {
                "cmd": cmd,
                "env": {
                    k: v
                    for k, v in env.items()
                    if k.startswith(("ANTH", "CLAUDE", "DISABLE", "MAX"))
                },
            },
            indent=1,
        )
    )

    proxy = subprocess.Popen(
        [sys.executable, str(HERE / ("fake_upstream.py" if a.fake else "proxy.py")), str(req)],
        stdout=subprocess.DEVNULL,
        stderr=open(run / "proxy.err", "w"),  # noqa: SIM115 - lives as long as the proxy
    )
    time.sleep(0.7)
    before = log_counts()
    t0 = time.time()
    out = open(run / "stdout.jsonl", "w")  # noqa: SIM115
    proc = subprocess.Popen(
        cmd,
        cwd=repo,
        env=env,
        stdin=subprocess.PIPE,
        stdout=out,
        stderr=open(run / "stderr.log", "w"),  # noqa: SIM115
        text=True,
        start_new_session=True,
    )
    assert proc.stdin is not None
    proc.stdin.write(PROMPT)
    proc.stdin.close()
    killed = False
    while proc.poll() is None:
        time.sleep(1)
        n = len(list(req.glob("*v1_messages*.json")))
        if n > a.max_requests or time.time() - t0 > a.timeout:
            os.killpg(proc.pid, 9)
            killed = True
            break
    proc.wait()
    wall = time.time() - t0
    time.sleep(0.5)
    proxy.terminate()
    after = log_counts()
    # log excerpt for this run
    lines = LOG.read_text(errors="replace").splitlines()[before["lines"] :]
    (run / "ollama.log").write_text("\n".join(lines) + "\n")
    result = None
    for line in (run / "stdout.jsonl").read_text().splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            result = {
                k: ev.get(k)
                for k in ("subtype", "num_turns", "duration_ms", "is_error", "structured_output")
            }
    commits = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--count", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    summary = {
        "label": a.label,
        "wall_s": round(wall, 1),
        "killed": killed,
        "requests": sorted(p.name for p in req.glob("*.json") if "meta" not in p.name),
        "restored": after["restored"] - before["restored"],
        "forced": after["forced"] - before["forced"],
        "commits": commits,
        "calc": (repo / "calc.py").read_text().splitlines()[1],
        "result": result,
    }
    (run / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
