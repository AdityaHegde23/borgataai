# CLAUDE.md — Borgata

Borgata is a local multi-agent orchestration system run like a crime family: an **Underboss** (deterministic engine + an agent with its own dossier), one agentic **Consigliere** per **racket** (managed project), and **Capos** (Claude Code headless hits) on the local crew (`qwen4:35b-a3b-nvfp4`, D-066) or the Claude crew (`claude_model`, default Opus). **The full spec is `docs/PROJECT.md`**; its glossary (§20) maps every family term to its plain meaning. Read the relevant section before any architectural change, and update it in the same change when a decision moves.

Borgata itself is generic. Concrete stacks, git hosts or rackets (e.g. a dbt + SQL migrations repo) appear only as labelled examples in docs and as plugins in code, never as assumptions in the core.

**Jimmy** (the Underboss's voice and Don's personal assistant, `src/borgata/audience/`) has his own spec, decisions and roadmap in `docs/jimmy/` and prompts in `config/jimmy/prompts/`. Keep his docs there, not in `PROJECT.md` / `DECISIONS.md`. Only `cli_audience`, `agent_mcp` and `books/routes/jimmy` may import him.

## Current phase

All phases (0–8, `docs/PROJECT.md` §17) are built and in review as stacked PRs. New work: file an issue first, keep to the spec, record decisions in `docs/DECISIONS.md`.

## Hard rules

- `src/borgata/underboss/engine/` and `src/borgata/lookout.py` must never import LLM libraries (langchain, langgraph, ollama, anthropic). A test enforces this; keep it passing.
- P1 decisions are rule-based code in the engine. The Underboss agent may only word the message, and a template covers it if the model is slow or down.
- The Underboss agent and the Consiglieres are agents, but their guards are code: vetting, crew floor, sit-down triggers, budgets and caps are enforced inside their tools, never by prompt.
- Rackets are isolated: no code path may read one racket's dossier, context or turf while working on another. Consigliere tools are bound to one racket at construction and take no `racket_id`. Only the Underboss reads across rackets, and only kick-ups and the Books' state; it acts downward through ledgered orders, never by reading racket internals.
- The Underboss never reads sit-down details, only `sitdown_required` and urgency.
- No autonomous deploy, and no autonomous merge into a protected branch. Agents push job branches and open PRs only. The one merge Borgata does itself is code (`automerge.py`, D-042): into a work branch Don chose, with "Wait for me to merge" off, local rackets only, never into the base branch, `main` or `master`, never for critical tasks, and only after vetting passed on HEAD.
- Never use `--dangerously-skip-permissions` in Capo launches.
- Each crew plugin builds its hit's environment explicitly from an allowlist; local-crew `ANTHROPIC_*` variables must never leak into Claude-crew hits.
- Agent ticks on Claude Code (D-049) get only Borgata's tools through `borgata.agent_mcp` (`--tools ""`, `--strict-mcp-config`), Borgata's own system prompt and the Claude crew's env allowlist. Guards stay in the tool code; the MCP server takes no racket id beyond the one hit it was started for.
- Anthropic API keys live only in the macOS Keychain (`keys.py`); the Books only ever show whether one exists, masked.
- No secrets in code, config, manifests, dossiers, contracts, kick-ups or logs. Use the macOS Keychain via `keyring`. Omertà (secret scan) runs on every diff.
- Enlisted rackets are always registered with `blessed = 0`; a racket's own manifest can't bless it.
- Code changes reach a racket repo only through a Capo's job branch. Borgata's own per-racket state lives in the racket's `.borgata/` (D-037): `dossier/` (raw/ + wiki/) and `local/` (index.db, checkpoints.db), both git-ignored by `.borgata/.gitignore` and never part of a Capo diff (`.borgata/` is always out of vetting scope). `raw/` is read-only to every agent, and only that racket's Consigliere writes its wiki. Family state lives in `~/.borgata/`; nothing runtime lives in this repo.

## Modularity

- The core (`underboss`, `consigliere`, `capo`, `vetting`, `books`) depends only on `plugins/protocols.py` and the registry, never on concrete modules in `trades/`, `crews/`, `fronts/` or `wire/`. A test enforces this.
- A new stack means a new **trade** plugin plus a manifest, not core changes. Trades may only add restrictions, never remove family-wide ones.

## Conventions

- Python 3.12+, managed with `uv`. Type hints everywhere; `pyright` clean.
- `ruff` for lint and format. Small modules, small functions.
- Family names everywhere, including DB tables (`rackets`, `jobs`, `hits`, `kickups`, `sitdowns`, `dossier`, `whispers`, `ledger`, `wires`, `family`). Use the glossary; don't invent new synonyms.
- Plain SQL migrations in `migrations/NNN_name.sql`; never edit an applied migration.
- SQLite in WAL mode; all timestamps ISO-8601 UTC.
- Every state change writes a `ledger` row. Every Consigliere tool call too.
- LLM calls use small prompts from `config/*/prompts/` with pydantic-validated outputs or tool calls, one retry, then a deterministic fallback.
- Structured logging with `structlog` (JSON).

## Commands

```bash
uv sync                          # install
uv run pytest                    # tests
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run borgata db migrate        # apply migrations
uv run borgata enlist <path>     # add a racket (unblessed) and create its dossier
uv run borgata recruit           # daily check: archive rackets whose repo is gone
uv run borgata bless <racket>    # enable a racket
uv run borgata job add <racket> "<title>"   # add a job (until the Books exist)
uv run borgata send capo <job-id> --crew local|claude   # one Capo hit, now
uv run borgata roll-call         # list rackets, jobs and hits
uv run borgata start [--no-books]    # start (or resume) engine, Lookout, Books
uv run borgata stop                  # pause everything; work resumes on start (Ollama untouched)
uv run borgata status
uv run borgata underboss run [--once]   # the engine loop
uv run borgata underboss tick [--fallback]   # one Underboss agent tick by hand
uv run borgata wire test [--channel NAME]   # really sends a test message
uv run borgata lookout run [--once]       # the watchdog
uv run borgata old-jobs index|search <racket>   # similar past work (§12)
uv run borgata associates list
uv run borgata bench run <cases.yaml> [--configs a,b]   # replay benchmark report
uv run borgata consigliere tick <racket> [--fallback]   # one tick by hand
uv run borgata books serve [--port 8765]   # the Books on 127.0.0.1
uv run borgata lay-low [--now|--off]   # global pause (--now kills running hits)
uv run borgata pause|resume <racket>
uv run borgata bank status|open|close
uv run borgata launchd render|install|uninstall
```

## Testing

- Unit tests for every rule in `underboss/engine/rules.py`, `underboss/engine/p1.py`, `underboss/agent/guards.py` and `consigliere/guards.py`.
- Concurrency test for atomic job checkout.
- Agent tests (Underboss and Consigliere) use a scripted fake model that emits canned tool calls, including invalid ones, to exercise guards and the deterministic fallback.
- Integration tests use a throwaway git repo fixture and a fake `claude` binary that returns canned JSON; never call real models in the default test suite. Mark real-model tests `@pytest.mark.live`.

## Dev workflow (building Borgata itself)

Hybrid, and a small version of Borgata's own model:

- **Claude (opus) plans and reviews.** It reads the spec, splits work into small jobs, writes each job's prompt, and reviews every diff before it lands. Architecture, security, isolation, guards, P1 rules and the engine stay with Claude.Use opus (`/model opus`) for this repo.
- **Qwen does UI and small jobs.** Templates/HTMX for the Books, CLI plumbing, boilerplate, test scaffolding, single-module changes with a clear spec. Delegate with:

  ```bash
  scripts/qwen-capo.sh <job-slug> "<prompt>"     # or @path/to/prompt.md
  ```

  `QWEN_CAPO_HARNESS=qwen` runs the hit on Qwen Code instead of Claude Code (D-062).
  It runs the local model (`qwen4:35b-a3b-nvfp4`) through Ollama on its own worktree (`../borgataai-turf/<job-slug>`, branch `agent/<job-slug>`), with an allowlisted environment and no `--dangerously-skip-permissions`. The result JSON goes to `../borgataai-turf/logs/`.
- **Interactive Qwen session:** `scripts/claude-qwen.sh` runs Claude Code itself on Qwen, with every model alias and subagent mapped to it. Ollama serves one request at a time for this model, so subagents queue (D-060).
- **Nothing from Qwen merges without review.** Claude reviews the job branch (`git log -p main..agent/<slug>`), runs tests, ruff and pyright, and fixes or re-delegates. Merging is Don's call.
- Qwen prompts must be self-contained: name the files, the spec section, the acceptance check, and what not to touch.

## Tracking

- Every task gets a GitHub issue on `AdityaHegde23/borgataai` with its phase milestone (`Phase N — …`), including small ones. Commits and PRs reference it (`Closes #N`).
- Work lands through a branch and PR; Don merges.

## Claude Code memory

Auto-memory for this repo lives in `.claude/memory/` (set by `autoMemoryDirectory` in `.claude/settings.local.json`). It is git-ignored and stays on the machine, because the repo is public. Still no secrets in it.

## When unsure

Ask Don rather than guessing on anything touching security, isolation, branch permissions, Consigliere guards, or the P1 rules.
