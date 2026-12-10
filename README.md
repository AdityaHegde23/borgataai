<div align="center">

<img src="src/borgata/books/static/logo.svg" width="80" alt="Borgata logo">

# Borgata

### An AI engineering team that runs on your laptop, works through the night, and never ships without you.

Borgata runs a crew of coding agents across all your repositories. They plan, code, test and open
pull requests. A free local model does most of the work, and Claude handles the jobs that need it.
**Agents decide what to do. Plain code decides what they're allowed to do.**

[![License: MIT](https://img.shields.io/badge/license-MIT-black.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-black.svg)
![Tests](https://img.shields.io/badge/tests-836%20passing-black.svg)
![Type checked](https://img.shields.io/badge/pyright-clean-black.svg)
![Runs locally](https://img.shields.io/badge/runs-100%25%20local-black.svg)

[**Website**](https://adityahegde23.github.io/borgataai/) ·
[How it works](#how-it-works) · [The safety model](#the-safety-model) ·
[Quick start](#quick-start) · [Engineering](#engineering) · [Spec](docs/PROJECT.md) ·
[Decision log](docs/DECISIONS.md)

<br>

<img src="docs/images/home.png" alt="The Books: hits running, work done today, the Morning Word and Ask the Underboss">

</div>

---

## The problem

Coding agents are good enough to do real work. Running them is the hard part:

- **They need babysitting.** One agent in one terminal, watched by one person, is not leverage.
- **They're expensive at scale.** Sending every follow-up refactor and missing test to a frontier
  model costs a lot for work that's mostly routine.
- **"Please don't" isn't a safety model.** A rule in a prompt is a suggestion. The model can
  ignore it, forget it, or be talked out of it by a malicious README.
- **"Done" is self-reported.** An agent saying it finished doesn't mean the tests pass.

Most of the work on a codebase isn't hard, it's just *there*. Borgata is built to take that work
off your plate across every repository you own, at near-zero marginal cost, without giving up
control.

## What Borgata does

You add repositories and tasks. Borgata does the rest and only interrupts you when a decision is
genuinely yours.

- 🧠 **One planning agent per project.** Each repository gets its own Consigliere. It reads the
  code and your documents, keeps a linked wiki about the project, splits requests into jobs,
  briefs the coding agents and reviews their work.
- ⚙️ **Coding agents in isolated worktrees.** Each job runs as a headless Claude Code session (a
  *Capo*) on its own git worktree and job branch.
- 💸 **Cheapest capable model first.** Jobs run on a local model (Qwen via Ollama, $0) by default
  and move to Claude only for critical work, high-priority projects, or after the local model
  fails. A weekly budget ("the Bank") is enforced in code.
- ✅ **Done means vetted.** Your tests, linters, a secret scan and a scope check decide whether a
  job passed, and they run as plain subprocesses. Then a PR opens, and you merge.
- 🙋 **Questions instead of guesses.** When an agent is unsure, it asks: a card on the board with
  suggested one-click answers.
- 🎙️ **A voice for the whole operation.** Say "Jimmy" and ask what got done today. Jimmy, the
  Underboss's voice, answers from the live state of every project.
- 📒 **Everything on the record.** Every state change and every agent tool call writes a row to
  an append-only ledger.

## How it works

Borgata is organized like a crime family. The names are memorable, and each maps to a plain
engineering role:

| Role | Plain meaning | Responsibility |
|---|---|---|
| **Don** | You | Add projects and tasks, answer questions, merge PRs |
| **Underboss** | Deterministic scheduler + one agent (Jimmy) | Queue, timeouts, retries, alerts, daily briefing; sees across projects through summaries only |
| **Consigliere** | One planning agent per project | Plans, writes job contracts, picks the model, reviews results, keeps the project wiki |
| **Capo** | One headless Claude Code run | Codes one job on its own worktree, commits to a job branch |
| **Vetting** | Plain subprocesses, no LLM | Tests, lint, secret scan (*Omertà*), scope check |
| **Lookout** | Independent watchdog, no LLM | Alerts you if the engine itself goes quiet |
| **The Books** | The web app | Kanban, dossiers, hits, settings on `127.0.0.1` |

```mermaid
flowchart LR
    Don(["You"]) -- "task / answer" --> Books["The Books"]
    Books --> DB[("SQLite<br/>state + ledger")]
    DB --> UB["Underboss engine<br/>queue · timeouts · P1 rules"]
    UB -- "wake" --> C["Consigliere<br/>(one per project)"]
    C -- "contract + crew" --> Capo["Capo<br/>claude -p on its worktree"]
    Capo --> V{"Vetting<br/>tests · lint · secret scan · scope"}
    V -- "fails" --> Capo
    V -- "passes" --> PR["Pull request"]
    PR -- "you merge" --> Done(["done"])
    C -. "question" .-> SD["Sit-down"] -.-> Don
    UB -. "P1 only" .-> Wire["iMessage / ntfy"] -.-> Don
```

**The lifecycle of a task:**

1. **Enlist** a repository. It's registered *unblessed* (inert), and a dossier is created in its
   git-ignored `.borgata/` folder. Nothing in your repo changes.
2. **Brief** it by dropping specs and notes into the dossier's `raw/` folder.
3. **Bless** it. The Consigliere onboards: it reads the repo and your documents, writes a linked
   markdown wiki, and asks about anything it can't work out.
4. **Add tasks.** The Consigliere splits big ones, finds similar past commits to copy conventions
   from, and writes a contract for a Capo.
5. **The Capo codes** on its own worktree, on the local crew by default.
6. **Vetting decides.** Failures go back to the same Claude Code session with the error. Repeated
   local failures escalate to Claude.
7. **A PR opens.** The job is done when *you* merge it.

`backlog → ready → in_progress → vetting → in_review → done`, plus `failed`, `blocked` and
`sitdown`. Every transition is ledgered.

## The safety model

Borgata's central design bet: **an agent's freedom should be bounded by code, not by its prompt.**
Agents choose *what* to do; deterministic Python decides *whether it's allowed*. Every rule below
lives inside a tool or the engine and has tests:

| Guarantee | How it's enforced |
|---|---|
| Never merges into your base branch, never deploys | Agents can only push `agent/*` branches and open PRs. The one merge Borgata performs is into a work branch you chose, for non-critical jobs that passed vetting on HEAD. |
| Never runs Claude Code unsandboxed | No `--dangerously-skip-permissions`, ever. Capos get explicit allow/deny tool lists and `--strict-mcp-config`. |
| Projects can't see each other | A Consigliere's tools are bound to one project at construction and take no project ID. Only the Underboss reads across projects, and only through summaries. |
| A model can't decide whether to page you | Urgent (P1) alerts are rule-based engine code. A model may only word the message, with a template fallback after 30 s. A test fails the build if the engine ever imports an LLM library. |
| Secrets stay secret | API keys live only in the macOS Keychain. A `gitleaks` scan runs on every diff, contract, dossier write and report. |
| Nothing starts on its own | New projects are unblessed, and a repo's own manifest can't bless itself. |
| Local and Claude credentials never mix | Each model backend builds its process environment from an explicit allowlist. |

## The Books

A local dashboard (FastAPI + HTMX, live over SSE) with light and dark themes, a `⌘K` jump bar,
and nothing exposed beyond `127.0.0.1`.

<table>
<tr>
<td width="50%"><b>A board per project.</b> Tasks move through To do, In progress, Review, Needs you and Done on their own, showing priority, model, attempts and blockers.<br><br><img src="docs/images/board.png" alt="A project's kanban board"></td>
<td width="50%"><b>Questions with one-click answers.</b> Each sit-down explains why the agent is asking and suggests answers.<br><br><img src="docs/images/sitdowns.png" alt="Sit-downs with suggested answers"></td>
</tr>
<tr>
<td><b>Onboarding and the dossier.</b> A setup checklist, your source documents, and the wiki the agent writes from them.<br><br><img src="docs/images/setup.png" alt="Setup checklist and dossier"></td>
<td><b>A living project wiki.</b> Linked pages with sources and backlinks, written and maintained by the Consigliere.<br><br><img src="docs/images/wiki.png" alt="A dossier wiki page"></td>
</tr>
<tr>
<td><b>Every hit, accounted for.</b> What's running across all projects, with a kill switch.<br><br><img src="docs/images/hits.png" alt="Running hits"></td>
<td><b>Full cost visibility.</b> Model, tokens, cost, timings, outcome and PR for every run.<br><br><img src="docs/images/hit.png" alt="One hit's details"></td>
</tr>
<tr>
<td><b>Model routing and the Bank.</b> Choose which agents think locally or on Claude, and how they reach it.<br><br><img src="docs/images/settings.png" alt="Family settings"></td>
<td><b>Dark mode.</b><br><br><img src="docs/images/home-dark.png" alt="The Books in dark mode"></td>
</tr>
</table>

<sub>Screenshots show demo projects.</sub>

## Quick start

**Requirements:** macOS · Python 3.12+ with [`uv`](https://docs.astral.sh/uv/) ·
[Claude Code](https://claude.com/claude-code) (logged in) · [Ollama](https://ollama.com) 0.40+ with
`qwen4:35b-a3b-nvfp4` · `git` · [`gitleaks`](https://github.com/gitleaks/gitleaks). Optional: `gh` for
GitHub, or the Azure CLI with the devops extension for Azure DevOps.

```bash
git clone https://github.com/AdityaHegde23/borgataai && cd borgataai
uv sync
uv run borgata db migrate
uv run borgata books serve          # → http://127.0.0.1:8765
```

Add a project from the home page (or `uv run borgata enlist <path>`), drop documents into its
dossier, bless it, then start the family:

```bash
uv run borgata start                # engine, Lookout and Books in the background
uv run borgata status
uv run borgata stop                 # pause; `start` resumes interrupted sessions where they left off
```

<details>
<summary><b>Before real use</b></summary>

- **Phone alerts (P1 only):** set `[wire] imessage_to` in `config/borgata.toml`, optionally
  `keyring set borgata ntfy_topic`, then `uv run borgata wire test`.
- **Git hosts:** `gh auth login` (or `keyring set borgata github_token`) for GitHub; the Azure CLI
  for Azure DevOps. Keep branch protection on your base branches.
- **Agents on Claude (optional):** choose *Claude Code (your plan)* in Family settings, or
  `keyring set borgata anthropic_api_key`. Otherwise every agent runs on the local model.
- **Always on:** `uv run borgata launchd install` runs the engine, Lookout, Books and a daily
  Recruiter check as launchd agents.
- Behind a TLS-intercepting proxy? `export UV_SYSTEM_CERTS=1`.

</details>

<details>
<summary><b>All commands</b></summary>

| Command | What it does |
|---|---|
| `borgata start [--no-books]` / `stop` / `status` | Run, pause or inspect the whole family |
| `borgata enlist <path>` / `bless <racket>` | Add a project (unblessed), then enable it |
| `borgata job add <racket> "<title>"` | Add a task from the terminal |
| `borgata roll-call` | List projects, jobs and hits |
| `borgata send capo <job-id> --crew local\|claude` | Run one Capo now |
| `borgata consigliere tick <racket> [--fallback]` | One Consigliere tick by hand |
| `borgata underboss run [--once]` / `tick` | The engine loop / one Underboss agent tick |
| `borgata audience run [--once]` | Jimmy's ear: listen, then one spoken answer |
| `borgata pause\|resume <racket>` | Pause or resume one project |
| `borgata lay-low [--now\|--off]` | Global pause; `--now` kills running hits |
| `borgata bank status\|open\|close` | Check or override the Claude budget |
| `borgata old-jobs index\|search <racket>` | Find similar past work |
| `borgata bench run <cases.yaml> [--configs a,b]` | Replay benchmark across configurations |
| `borgata books serve [--port 8765]` | Serve the Books on `127.0.0.1` |
| `borgata launchd render\|install\|uninstall` | Manage the launchd services |

All commands run through `uv run`. The full list is in [`CLAUDE.md`](CLAUDE.md#commands).

</details>

## Architecture

```
src/borgata/
  underboss/     deterministic engine (no LLM imports, test-enforced) + the Underboss agent
  consigliere/   per-project agent, its guarded tools and deterministic fallback
  capo/          worktree setup, contracts, the headless Claude Code runner
  vetting/       Omertà (secret scan), scope, commit hygiene, per-trade steps
  audience/      Jimmy: wake word, speech, the voice loop
  books/         the web app (routes, templates, static)
  trades/ crews/ fronts/ wire/     plugins behind plugins/protocols.py
  dossier/ old_jobs/ associates/ bench/
migrations/      plain SQL, append-only
docs/            PROJECT.md (spec), DECISIONS.md, research/
```

- **One source of truth.** A single SQLite database in WAL mode holds projects, jobs, hits,
  questions and the ledger. Job checkout is atomic and covered by a concurrency test.
- **Bounded agent ticks.** Agents wake on an event or schedule, act within a step, token and time
  budget, checkpoint (LangGraph), and exit. There are no unbounded LLM loops.
- **Graceful degradation.** Every LLM call has a pydantic-validated output, one retry, and then a
  deterministic fallback. If the model is slow or down, the system keeps running.
- **Small core, pluggable edges.** The core depends only on protocol interfaces, and a test
  enforces this. A new stack, git host, model backend or alert channel is a plugin.

| Plugin point | Built in |
|---|---|
| **Trades** (project types) | `generic`, `python`, `web` |
| **Crews** (model backends) | `local_ollama`, `claude` |
| **Fronts** (git hosts) | `local`, `github`, `azure_devops` |
| **Wire** (alert channels) | `imessage`, `facetime`, `ntfy` |
| **Associates** (MCP tools) | Configured per project in `config/associates.toml` |

**Stack:** Python 3.12 · uv · LangGraph · FastAPI · Jinja2 · HTMX · SSE · SQLite (WAL) · Typer ·
structlog · pydantic v2 · Claude Code (headless) · Ollama · launchd.

## Engineering

Borgata went from first commit to a working system across nine build phases in about eleven
weeks (2026-09-24 to 2026-12-10).

| | |
|---|---|
| Source | ~25k lines of typed Python, `pyright` clean |
| Tests | 836 passing (~12k lines). No real model calls: a fake `claude` binary, throwaway git repos, and a scripted fake model that emits valid *and invalid* tool calls to exercise every guard |
| Architecture rules as tests | Engine never imports LLM libs · core never imports concrete plugins · only three modules may import Jimmy |
| Decision log | [58 recorded architecture decisions](docs/DECISIONS.md), each with *why* and *how to undo*, plus [16 for Jimmy](docs/jimmy/DECISIONS.md) |
| Spec | A 1,100-line [design spec](docs/PROJECT.md), kept in sync with the code |
| Schema | 16 append-only SQL migrations |

**Built with its own philosophy.** Borgata was developed with the same hybrid model it automates.
Claude (Opus) planned, wrote job prompts and reviewed every diff. A local Qwen model running
through Claude Code handled UI work and well-specified small jobs on isolated worktrees, and
nothing merged without review. The [overnight runner](overnight/) and
[`scripts/qwen-capo.sh`](scripts/qwen-capo.sh) are the dogfooding tools from that process.

**Measuring instead of guessing.** A [replay benchmark](docs/PROJECT.md#18-replay-benchmark)
replays completed jobs from their parent commit under different configurations (local vs Claude,
with or without the Consigliere, different models) and scores vetting pass rate, convention
match with the real historical change, interventions, wall time, tokens and spend.

### Research notes

- [**Qwen4-35B-A3B vs Qwen3.8-27B for local agentic coding**](docs/research/qwen4-35b-a3b-vs-qwen3.8-27b.md):
  dense to sparse MoE, Qwen Sparse Attention, the benchmark deltas that matter for a coding crew,
  and the A/B plan before switching the local crew.
- [**Good, bad and ugly: Qwen3.8-27B vs Claude Code + Opus**](docs/research/model-usage-insights.md):
  what ~1,750 real agent runs taught us about a local model and a frontier one.

## Roadmap

- [x] Move the local crew to Qwen4-35B-A3B ([research note](docs/research/qwen4-35b-a3b-vs-qwen3.8-27b.md), [what we learned on Qwen3.8 and Opus](docs/research/model-usage-insights.md))
- [ ] Benchmark: a proper case set and an external baseline (#56)
- [ ] CI on GitHub Actions: tests, ruff, pyright, gitleaks (#54)
- [ ] Per-role Ollama Modelfiles (#52) and family-wide named subagents (#51)
- [ ] Jimmy: a task board with spoken reminders, and more read-only inboxes ([roadmap](docs/jimmy/ROADMAP.md))

## Contributing

Read [`docs/PROJECT.md`](docs/PROJECT.md) before architectural changes, and update it in the
same change. Record decisions in [`docs/DECISIONS.md`](docs/DECISIONS.md). Working rules for
contributors, human or agent, are in [`CLAUDE.md`](CLAUDE.md).

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

## License

[MIT](LICENSE) © 2026 Aditya Hegde
