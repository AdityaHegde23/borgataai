<div align="center">

<img src="src/borgata/books/static/logo.svg" width="72" alt="Borgata logo">

# Borgata

**A local crew of AI agents that keeps building your projects while you sleep — and never ships without you.**

Agents plan, code, test and open pull requests across all your repos, on a free local model by
default and on Claude when it matters. Code decides what's allowed, you decide what ships.

[Quick start](#quick-start) · [How it works](#how-it-works) · [The Books](#the-books) ·
[Safety](#what-borgata-will-never-do) · [Commands](#commands) · [Spec](docs/PROJECT.md) ·
[Decisions](docs/DECISIONS.md)

<br>

<img src="docs/images/home.png" alt="The Books home page: hits running, jobs done today, the Morning Word and Ask the Underboss">

</div>

---

## Why Borgata

Most of the work on a project isn't hard, it's just *there*: the follow-up refactor, the missing
tests, the fifth pipeline that looks like the other four. Borgata takes that work off your
plate across every repo you give it, and stays out of the way until it needs a decision.

- **Always on, locally.** Runs on your Mac as a few launchd services. Coding runs on Qwen through
  Ollama for free; jobs that need it go to Claude.
- **One agent per project.** Each project gets a Consigliere that learns the repo, keeps a wiki
  about it, splits your requests into jobs, briefs the coding agents and reviews their work.
- **You only see what needs you.** A kanban board, a daily briefing and questions with
  one-click answers. Your phone only buzzes for genuine emergencies.
- **Done means tested.** A job is done when its checks pass and you merge the PR, not when an
  agent says so.
- **Guards live in code.** Budgets, crew choice, secret scanning, branch rules and project
  isolation are enforced by plain Python, not by asking a model nicely.

## The family

Borgata is run like a crime family. The names are fun, but each one maps to a plain role
(full glossary: [`docs/PROJECT.md` §20](docs/PROJECT.md#20-glossary)).

| Role | What it is | What it does |
|---|---|---|
| **Don** | You | Add projects, add tasks, answer questions, merge PRs |
| **Underboss** | Deterministic engine + an agent named Jimmy | Runs the queue, timeouts, retries and alerts; writes the Morning Word; answers when Don says "Jimmy" or asks on the Books |
| **Consigliere** | One agent per project | Plans, splits jobs, writes contracts, picks a crew, reviews results, opens PRs, keeps the wiki |
| **Capo** | One headless Claude Code run | Does the coding for one job on its own git worktree, then commits to a job branch |
| **Lookout** | Separate watchdog, no LLM | Alerts you if the engine itself goes quiet |
| **Racket** | A project | A git repo you enlisted |
| **Crew** | Model backend | `local` (Qwen via Ollama) or `claude` (Opus by default) |
| **Sit-down** | A question for you | Shows up on the board with suggested answers |
| **The Books** | The web app | Kanban, dossiers, hits and settings on `127.0.0.1:8765` |

## How it works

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

1. **Enlist a project.** Paste a repo path on the Books. Borgata registers it *unblessed* and
   creates a dossier under the repo's git-ignored `.borgata/` folder. Nothing in your repo changes.
2. **Brief it.** Drop specs, briefs and notes into the dossier's `raw/` folder.
3. **Bless it.** The Consigliere's first job is onboarding: it reads the repo and your documents,
   builds a linked markdown wiki, and asks about anything it can't work out.
4. **Add tasks.** The Consigliere picks them up, splits big ones, finds similar past commits to
   copy from, and writes a contract for a Capo.
5. **The Capo codes** on its own worktree and job branch. Borgata picks the crew: local by
   default, Claude for P1 projects, critical jobs or after the local crew fails.
6. **Vetting decides.** Your tests, linters, a `gitleaks` secret scan and a scope check run as
   plain subprocesses. Failures go back to the same Claude Code session to fix.
7. **A PR opens.** You review and merge. The job is done when the PR is merged.

Job lifecycle: `backlog → ready → in_progress → vetting → in_review → done`, with `failed`,
`blocked` and `sitdown` branches. Every state change writes a row to the ledger.

## The Books

The Books is the dashboard, served by FastAPI + HTMX with live updates over SSE. Light and dark
themes, a `⌘K` jump bar, and nothing exposed beyond `127.0.0.1`.

### A board per project

Tasks move through To do, In progress, Review, Needs you and Done on their own. Cards show
priority, crew, attempts and what each job is waiting on.

<img src="docs/images/board.png" alt="A project's kanban board with jobs in progress and done">

### Questions with one-click answers

When the Consigliere is unsure, it asks instead of guessing. Each sit-down comes with suggested
answers and a "why it's asking" section.

<img src="docs/images/sitdowns.png" alt="Sit-downs: the Consigliere's questions with suggested answers">

### Onboarding and the dossier

Every project has a setup checklist and a dossier: your documents in `raw/`, and the wiki the
Consigliere writes from them, with links, backlinks and sources.

<table>
<tr>
<td><img src="docs/images/setup.png" alt="Setup checklist and dossier for a project"></td>
<td><img src="docs/images/wiki.png" alt="A wiki page with metadata, sources and backlinks"></td>
</tr>
</table>

### Every hit, accounted for

See what's running across all projects and stop anything. Each hit records its crew, model,
tokens, cost, outcome and a link to its PR.

<table>
<tr>
<td><img src="docs/images/hits.png" alt="Running hits across projects with kill buttons"></td>
<td><img src="docs/images/hit.png" alt="One hit: timings, tokens, cost and the Capo's report"></td>
</tr>
</table>

### Family settings and the Bank

Choose whether the Underboss and Consiglieres think on the local model or on Claude, and whether
they reach Claude through your Claude Code plan or an API key (kept in the macOS Keychain only).
The **Bank** in the header tracks your weekly Claude limit; when it closes, everything falls
back to the local crew.

<table>
<tr>
<td><img src="docs/images/settings.png" alt="Family settings: models and how agents reach Claude"></td>
<td><img src="docs/images/home-dark.png" alt="The Books home page in dark mode"></td>
</tr>
</table>

## What Borgata will never do

These are enforced in code and covered by tests:

- **Merge into your base branch or deploy.** Agents push `agent/*` branches and open PRs. The only
  merge Borgata does itself is into a work branch you chose, for non-critical jobs that passed
  vetting, when you've turned "Wait for me to merge" off.
- **Run Claude Code with `--dangerously-skip-permissions`.** Capos get explicit allow and deny
  lists, `--strict-mcp-config`, and a read-only snapshot of the dossier.
- **Mix projects.** Each Consigliere's tools are bound to one project at construction. Only the
  Underboss sees across projects, and only through summaries and board state.
- **Let a model decide an alert.** P1 rules (stale engine, unwritable database, secret leaked,
  critical job failed, …) are plain code. The model may only word the message, with a template
  fallback after 30 seconds.
- **Store secrets anywhere but the Keychain.** Omertà (`gitleaks`) scans every diff, contract,
  dossier write and kick-up.
- **Start work on its own.** Enlisted projects start unblessed, and a repo's own manifest can't
  bless itself.
- **Leak local-model settings into Claude runs.** Each crew builds its environment from an
  allowlist.

## Quick start

### Requirements

- macOS (launchd, Keychain, iMessage) with Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- [Claude Code](https://claude.com/claude-code), logged in
- [Ollama](https://ollama.com) running natively with `qwen3.8:27b` pulled (for the local crew)
- `git` and [`gitleaks`](https://github.com/gitleaks/gitleaks)
- Optional: `gh` for GitHub, Azure CLI with the devops extension for Azure DevOps

### First run

```bash
uv sync
uv run borgata db migrate
uv run borgata books serve          # open http://127.0.0.1:8765
```

> Behind a TLS-intercepting proxy? `export UV_SYSTEM_CERTS=1` before running `uv`.

On the home page, paste a repo path to add a project (or `uv run borgata enlist <path>`). Set
its flags, drop documents into its dossier, and bless it. Then start the family:

```bash
uv run borgata start                # engine, Lookout and Books in the background
uv run borgata status
uv run borgata stop                 # pause everything; `start` resumes where it left off
```

`stop` puts running jobs back in the queue without counting an attempt, and `start` lets each
Capo continue its interrupted Claude Code session. Ollama is left alone and unloads itself after
10 minutes.

### Before real use

- **Phone alerts (P1 only):** set `[wire] imessage_to` in `config/borgata.toml`, optionally
  `keyring set borgata ntfy_topic`, then `uv run borgata wire test` (sends a real message).
- **Git hosts:** `gh auth login` (or `keyring set borgata github_token`) for GitHub; the Azure
  CLI with the devops extension for Azure DevOps. Keep branch protection on your base branches.
- **Agents on Claude (optional):** choose *Claude Code (your plan)* in Family settings, or store
  an API key with `keyring set borgata anthropic_api_key`. Without either, the Consigliere and
  Underboss run on the local model.
- **Always on:** `uv run borgata launchd install` loads the engine, Lookout, Books and the daily
  Recruiter check as launchd agents. `uv run borgata launchd uninstall` removes them.

## Commands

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
| `borgata jimmy google setup\|connect\|read` | Store Jimmy's Google client, allow it, and read mail, Chat, and calendar |
| `borgata jimmy microsoft setup\|connect\|read` | Store Jimmy's Entra app, allow it, and read Outlook, Teams, and calendar |
| `borgata pause\|resume <racket>` | Pause or resume one project |
| `borgata lay-low [--now\|--off]` | Global pause; `--now` kills running hits |
| `borgata bank status\|open\|close` | Check or override the Claude budget |
| `borgata old-jobs index\|search <racket>` | Find similar past work |
| `borgata bench run <cases.yaml> [--configs a,b]` | Replay benchmark across configurations |
| `borgata books serve [--port 8765]` | Serve the Books on `127.0.0.1` |
| `borgata launchd render\|install\|uninstall` | Manage the launchd services |

All commands run through `uv run`. The full list is in [`CLAUDE.md`](CLAUDE.md#commands).

## Configuration

- **`config/borgata.toml`** holds family defaults: data and turf paths, Capo wall-clock limit,
  local retries before escalation, per-job Claude budget, Consigliere step budget, dossier caps
  and crew models. Any field can be overridden with `BORGATA_<FIELD>`.
- **`config/underboss/`** holds the family rules in plain markdown: `rules.md`, `priorities.md`
  (what P1–P4 mean) and `don.md` (when and how to reach you).
- **`.borgata/racket.yaml`** in a project repo is an optional manifest: trade, vetting commands,
  allowed tools, associates, limits.
- **State** lives in `~/.borgata/` (database, logs, hit folders, worktrees). Each project's
  dossier and index live in its own git-ignored `.borgata/`. Nothing runtime lives in this repo.

## Plugins

The core is generic and only talks to `plugins/protocols.py`. A new stack, git host, model or
alert channel is a plugin, not a core change.

| Plugin point | Built in | Adds |
|---|---|---|
| **Trades** (project types) | `generic`, `python`, `web` | Vetting steps, crew floor, sit-down triggers |
| **Crews** (model backends) | `local_ollama`, `claude` | Model, environment allowlist, launch args |
| **Fronts** (git hosts) | `local`, `github`, `azure_devops` | Push branches, open PRs, report merges |
| **Wire** (alert channels) | `imessage`, `facetime`, `ntfy` | P1 delivery with fallback |
| **Associates** (tools) | Configured in `config/associates.toml` | MCP servers enabled per project |

Trades may add restrictions but can never remove family-wide ones such as Omertà or the scope
check.

## Tech stack

Python 3.12 · `uv` · LangGraph · FastAPI + Jinja2 + HTMX + SSE · SQLite (WAL) with plain SQL
migrations · Typer · structlog · pydantic v2 · Claude Code (headless) · Ollama · launchd.

## Development

```bash
uv run pytest                                          # 700+ tests, no real models
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

Tests use a throwaway git repo fixture, a fake `claude` binary and a scripted fake model that
emits canned and invalid tool calls to exercise the guards. Real-model tests are marked
`@pytest.mark.live`. A test also checks that the engine and Lookout never import an LLM library.

Before changing the architecture, read the relevant section of [`docs/PROJECT.md`](docs/PROJECT.md)
and update it in the same change. Decisions are recorded in [`docs/DECISIONS.md`](docs/DECISIONS.md).
Working rules for contributors (human or agent) are in [`CLAUDE.md`](CLAUDE.md).

## Repository layout

```
src/borgata/
  underboss/     engine (no LLM) and agent
  consigliere/   per-project agent, guarded tools and fallback
  capo/          worktree setup, contracts, the hit runner
  vetting/       Omertà, scope, commit hygiene, trade steps
  books/         the web app (routes, templates, static)
  trades/ crews/ fronts/ wire/   plugins
  dossier/ old_jobs/ associates/ bench/
config/          family settings, prompts, rules
migrations/      plain SQL, NNN_name.sql
docs/            PROJECT.md (spec), DECISIONS.md, images/
tests/
```
