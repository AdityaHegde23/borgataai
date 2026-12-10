# Borgata — Local Multi-Agent Orchestration System

> **Status:** Phases 0–8 built (2026-09-25) and waiting for Don's review as stacked PRs #30 → #36 → #41 → #42 → #43 → #44 → #45 → #46 → Phase 8. Decisions taken without Don: `docs/DECISIONS.md`.
> **Owner:** Don.
> **This file is the source of truth** for architecture and decisions. `CLAUDE.md` holds the short working rules and points here. When a decision changes, update this file in the same change.
>
> **Examples are examples.** Anything that names a concrete stack (dbt, Next.js, …), a git host, or a machine is illustrative. The core must stay generic; concrete stacks live in plugins (§5).

---

## 1. Purpose

Borgata is a local-first, always-on multi-agent system that takes over day-to-day building work across many isolated projects, called **rackets**. Each racket is a git repository Don enlists by giving Borgata its path (§8.7).

Agents do the work around the clock. Don gets a high-level picture of what's happening, answers decisions only when asked, and approves anything that ships.

**Example rackets** (illustrative only):

- A data-engineering repo (e.g. dbt models + SQL schema migrations) where most new jobs resemble past work.
- A small web app (e.g. a monitoring dashboard).
- An agentic AI prototype that Don works on hands-on, with Borgata doing the grunt work.

### Non-goals

- Not running production workloads. Existing schedulers and pipelines keep doing that.
- Not a replacement for CI/CD. The racket's existing CI stays the CI.
- Not an open chatbot. An Audience (§8.10) is one bounded question and answer, then the mic goes back to waiting.
- **No autonomous merges or deployments. Ever.** Agents open PRs; Don approves.

---

## 2. Core principles

1. **Agents decide, code enforces.** LLM agents choose *what* to do (plan, brief, review, ask). Plain code decides *whether it's allowed* (tiers, budgets, vetting, sit-down triggers, P1s) and owns scheduling, queueing, timeouts and retries.
2. **Isolation by default.** Rackets never see each other's context, dossier, tools or files. Only the Underboss sees across rackets, and only through kick-ups.
3. **One source of truth for state.** A single SQLite database (WAL mode) holds rackets, jobs, hits, kick-ups, sit-downs and the ledger.
4. **Bounded ticks.** Agents wake on a whisper or schedule, act within a step/token/time budget, checkpoint, and exit. No unbounded LLM loops.
5. **Vetting over prompting.** A job is done when its vetting passes, not when an agent says it's done.
6. **Don gates shipping.** Agents produce PRs. Protected branches are enforced server-side, not by prompts.
7. **Cheapest capable crew first.** The local crew (Qwen via Ollama) by default; the Claude crew  on escalation or by flag.
8. **Everything inspectable.** Dossiers are human-readable markdown, every hit is logged, every state change lands in the ledger.
9. **Alerting stays outside the LLM path.** The Underboss agent may word a P1; only the deterministic engine decides whether one fires.
10. **Small core, pluggable edges.** Stack-, host-, model- and channel-specific code lives behind plugin interfaces (§5).

---

## 3. The family (roles)

| Role | Implemented as | Sees | Can | Cannot |
|---|---|---|---|---|
| **Don** | The human | Everything | Bless rackets, approve PRs, answer sit-downs, set flags, add jobs, lay low | — |
| **Underboss** | Deterministic engine (**no LLM**) + agent with its own dossier (§3.2) | All kick-ups, the Books' state, family rules, its own dossier | Schedule, pause/resume, send orders to Consiglieres, raise family sit-downs, write the Morning Word, word P1s | Read racket dossiers or context, see sit-down details, write code, decide P1s |
| **Consigliere** | LLM agent in a guarded LangGraph shell, one per racket (§8.2) | Its own racket only | Plan, split jobs, write contracts, send Capos, review hits, open PRs after vetting, keep the dossier, call sit-downs, kick up | See other rackets, merge, deploy, bypass guards |
| **Capo** | Claude Code headless hit on its own turf (git worktree) | Its contract, its turf, its racket's dossier (read-only) | Write code, run tests, spawn soldiers, commit to its job branch, read its racket's dossier | Push to protected branches, touch other turf, edit the dossier |
| **Soldier / Made man** | Claude Code subagents | What the Capo gives it | Specialised sub-work | Anything outside the Capo's permissions |
| **Associate** | MCP server or tool, enabled per racket | — | DB access, web search, misc tools | Exist in a racket that hasn't enabled it |
| **Lookout** | Separate deterministic daemon, **no LLM** | The Underboss engine heartbeat | Send P1 if the engine goes quiet | Anything else |
| **Recruiter** | Deterministic: enlist + daily check | The paths Don gives it | Enlist rackets **unblessed**, create their dossier, archive vanished ones | Bless a racket, write into a racket repo |

### 3.1 Don

- Enlists rackets by pasting a repo path on the Books (or `borgata enlist <path>`), then blesses them (`blessed = 1`) and sets flags: priority, crew, deadline, associates.
- Drops business documents, specs and notes into a racket's dossier `raw/` folder; the Consigliere turns them into the racket's wiki.
- Adds jobs on a racket's page. The Consigliere picks them up on its next tick.
- Answers sit-downs on the racket page.
- Approves or rejects PRs on the racket's front (git host).
- Receives iMessage **only for P1**. Everything else is on the Books.

### 3.2 Underboss

One role, two layers. The **engine** keeps the family running even when no model is available; the **agent** understands what's going on and acts on it.

**Engine (deterministic, no LLM imports; enforced by a test)** — `underboss/engine/`
- Owns the job queue and dispatch: wakes Consiglieres, starts Capo hits, enforces concurrency limits.
- Loop management: timeouts, stall detection, retries, starvation guard, stale-racket detection (§9).
- Pause/resume rackets; global **lay low** (kill switch).
- Evaluates P1 rules and sends them over the Wire (§8.6). **Only the engine decides whether a P1 fires.**
- Runs the Recruiter (§8.7) and wakes the Underboss agent (§8.9).
- Writes the heartbeat the Lookout watches.

**Agent (LLM in a guarded shell, like the Consigliere)** — `underboss/agent/`
- Keeps its own **Underboss dossier**: the current cross-racket picture, its decisions, and what it has learned about how Don wants things run (§7.4).
- Reads kick-ups and the Books' state, works out what's latest and what matters, and acts downward through tools: sends **orders** to Consiglieres, wakes them, pauses/resumes rackets, boosts a racket in the queue, raises family-level sit-downs for Don.
- Writes the Morning Word (§8.8) and words P1 messages after the engine has fired them (template fallback).
- Answers Don's questions: typed on the Books, or spoken in an Audience (§8.10). His name is Jimmy.
- Details: §8.9.

**Family rules (in `config/underboss/`):**
- `rules.md` — what the Underboss does and how it behaves.
- `priorities.md` — what P1–P4 mean and default priorities.
- `don.md` — how and when to reach Don: tone, what's worth interrupting, quiet hours.

**Isolation:** the agent sees only kick-ups, the Books' state (racket and job status, counts, flags) and its own dossier. It never reads a racket's dossier, context, code, or sit-down details; it only knows a racket needs a decision (`sitdown_required`) and its urgency.

### 3.3 Consigliere (per racket)

- An **LLM agent** with a racket-scoped toolset, running in a deterministic LangGraph shell that owns checkpoints, interrupts, budgets and guards (§8.2).
- Deep understanding of one racket through its context, rules and dossier. Knows nothing about other rackets; its tools are bound to one `racket_id` and can't take another.
- Reads jobs (including new ones from Don), decides what to do, splits large jobs, writes Capo contracts, picks a crew (within the floor set by code, §10), reviews hit results and vetting reports, opens PRs, keeps the dossier, calls sit-downs, kicks up to the Underboss.
- Its value is in *what it asks for* and *how it checks the result*.

**Model:** its own crew setting (`consigliere_crew`), default local Qwen with tool calling. The Claude crew  is allowed per racket for hands-on or complex rackets. If the model is down or produces invalid tool calls twice in a row, the shell falls back to a deterministic policy (§8.2.4).

### 3.4 Capo (per hit)

- A single `claude -p` headless run on its own turf (a dedicated git worktree) for one job.
- Crew chosen by the Consigliere, clamped by code (§10): local Qwen through Ollama, or Claude .
- Follows the racket's rules and its contract. Commits to its job branch only.
- Spawns soldiers (subagents) freely within its permission set.
- Returns a structured result (`--output-format json`, optionally `--json-schema`).

### 3.5 Soldiers and made men

- **Soldiers:** any subagents Claude Code spawns during a hit. No special handling.
- **Made men:** reusable, named subagents defined as files:
  - Family-wide: `made_men/` in this repo, installed to `~/.claude/agents/` (e.g. `git-operator.md`, `test-writer.md`, `sql-reviewer.md`).
  - Per racket: `<racket>/.claude/agents/`.
- Use `model: inherit` in subagent frontmatter so soldiers run on the same crew as their Capo.

### 3.6 Associates

- Optional tools per racket, off by default: DB access, web search, anything else.
- Registered once in `config/associates.toml` (id → MCP server config, egress flag, notes).
- Enabled per racket by the `associates` list in its manifest / flags on the Books.
- **Enforced, not advisory:** the Capo dispatcher generates `mcp.json` in the hit folder (outside the turf, 0600, deleted after the hit; secrets from Keychain) and runs Claude Code with `--mcp-config <file> --strict-mcp-config`. A racket without an associate physically can't reach it (D-019).

---

## 4. Architecture

```
                          ┌──────────────────────────────┐
                          │             DON              │
                          │    The Books · iMessage      │
                          └──────▲───────────────▲───────┘
            status, sit-downs,   │               │ P1 only (the Wire)
            flags, jobs          │               │
┌────────────────────────────────┴───────────────┴──────────────────────┐
│ UNDERBOSS  engine (no LLM)  queue · ticks · timeouts · P1 rules       │
│            agent (LLM)      own dossier · orders · Morning Word · P1 text│
│   ├─ Recruiter              enlists rackets Don adds, unblessed       │
│   └─ Lookout (separate)     P1 if the Underboss heartbeat is stale    │
└───────────────▲──────────────────────────────┬────────────────────────┘
      kick-ups  │                              │ whisper / resume
┌───────────────┴──────────────────────────────▼────────────────────────┐
│ CONSIGLIERE × n   guarded shell (LangGraph, thread_id = racket_id)    │
│   muster → agent ⇄ guarded tools → wrap_up                            │
│                    send_capo ⏸ · call_sitdown ⏸   (⏸ = interrupt)     │
└───────────────────────────────┬───────────────────────────────────────┘
                                │ enqueue hit (contract + clamped crew)
┌───────────────────────────────▼───────────────────────────────────────┐
│ CAPO × m   claude -p on its turf (crew: local Qwen | Claude)          │
│   └── soldiers / made men (subagents)     └── associates (MCP, opt-in)│
└───────────────────────────────────────────────────────────────────────┘
        │                                                  │
        ▼                                                  ▼
  Crews (plugins): Ollama, Claude          SQLite (WAL): state + ledger
                                           LangGraph checkpoints (separate file)
```

### Components

| Component | Process | Notes |
|---|---|---|
| Underboss engine | launchd daemon, `KeepAlive` | Single writer for dispatch decisions; 60 s tick |
| Underboss agent | Invoked by the engine (§8.9) | Short-lived ticks; state in checkpoints + its dossier |
| Audience | launchd daemon, `KeepAlive` (§8.10) | Jimmy's ear and mouth. One question at a time; the model runs as an Underboss hit |
| Jimmy digest | launchd, daily at 03:30 (`docs/jimmy/`) | Folds the day's exchanges into Jimmy's notebook and memory book |
| Lookout | launchd daemon, separate | Checks Underboss heartbeat; P1 if stale |
| Recruiter | Library (enlist) + launchd daily check | `borgata enlist <path>`, `borgata recruit` |
| Consigliere runtime | Invoked by the Underboss per tick | Short-lived; state in checkpoints |
| Capo dispatcher | Invoked by the Underboss | One runner process per hit (`python -m borgata.capo.runner`), which runs `claude -p` with a wall-clock timeout; the engine can restart without killing hits (DECISIONS D-006) |
| The Books | FastAPI, launchd daemon | Kanban; reads/writes the same SQLite; SSE live updates |
| The Wire | Library used by Underboss/Lookout | Notifier; channels are plugins |

---

## 5. Modularity (plugin points)

The core (Underboss, Consigliere shell, Capo dispatcher, vetting runner, the Books) depends only on the interfaces below, never on a concrete implementation. Implementations register through a small in-process registry (`borgata.plugins`). Python entry points (`[project.entry-points."borgata.trades"]` etc.) are supported so plugins can later live outside this repo, but the built-ins ship in-tree.

| Plugin kind | Interface | Responsibility | Built-ins (initial) |
|---|---|---|---|
| **Trade** | `Trade` | What kind of racket this is: default vetting steps, old-job sources, crew-floor rules, sit-down triggers, contract hints | `generic`, `python`, `web`; `data_pipelines` as an **example** trade |
| **Crew** | `Crew` | A model backend for Capo hits: builds the explicit environment and `claude` args, reports cost | `local_ollama`, `claude` |
| **Front** | `Front` | Git host: open PR, read PR state (merged/rejected + feedback) | `github`, `azure_devops` |
| **Wire channel** | `WireChannel` | Deliver a message; report success/failure | `imessage`, `facetime`, `ntfy` |
| **Associate** | registry entry | MCP server config + egress flag | per `config/associates.toml` |
| **Vetting step** | `VettingStep` | One deterministic check returning pass/fail + trimmed output | `omerta` (secret scan), `scope`, `commit_hygiene`, `cmd` (generic shell command) |

Sketch of the core interfaces (`src/borgata/plugins/protocols.py`):

```python
class Trade(Protocol):
    name: str
    def vetting(self, racket: Racket) -> list[VettingStepSpec]: ...
    def old_job_sources(self, racket: Racket) -> list[str]: ...
    def crew_floor(self, job: Job, diff_paths: list[str]) -> CrewName | None: ...
    def sitdown_triggers(self, job: Job, diff_paths: list[str]) -> list[str]: ...  # reasons
    def contract_hints(self) -> str: ...              # short prompt fragment

class Crew(Protocol):
    name: CrewName                                    # "local" | "claude"
    model: str
    def build_env(self, source: Mapping[str, str] | None = None) -> dict[str, str]: ...  # allowlist only
    def claude_args(self, budget_usd: float | None) -> list[str]: ...
    def cost_usd(self, result: Mapping[str, Any]) -> float: ...  # real cost; local = 0

class Front(Protocol):
    name: str
    def open_pr(self, repo: Path, branch: str, base: str, title: str, body: str) -> str: ...
    def pr_state(self, pr_url: str) -> PrState: ...

class WireChannel(Protocol):
    name: str
    def send(self, message: str, *, urgent: bool) -> bool: ...

class VettingStep(Protocol):
    name: str
    def run(self, turf: Path, spec: VettingStepSpec) -> VettingResult: ...
```

Value types (`VettingStepSpec`, `VettingResult`, `PrState`) live in `protocols.py`; `Racket`, `Job` and `CrewName` in `borgata/models.py`. The registry refers to built-ins by dotted path and imports them lazily; listing plugin names never imports third-party code, and an entry point can't shadow a built-in name. The `github` and `azure_devops` fronts are registered from Phase 0 so manifests validate; their PR methods arrive in Phase 3.

Rules:
- A racket's manifest picks its `trade` and `front`; crews are selected per hit (§9).
- A trade can only *add* restrictions (a higher crew floor, more sit-down triggers, more vetting). It can't remove the family-wide ones (Omertà, scope, commit hygiene, no-merge).
- Adding a new stack means adding a trade module and a manifest, not touching the core.

---

## 6. Runtime environment

### 6.1 Hardware (example)

Designed for a single Apple Silicon Mac with plenty of unified memory (e.g. 48 GB), running the local crew on Metal. Adjust model sizes and parallelism (§6.2) to your machine.

### 6.2 Ollama (native, never in Docker: no Metal passthrough)

```bash
launchctl setenv OLLAMA_KEEP_ALIVE 10m
launchctl setenv OLLAMA_MAX_LOADED_MODELS 1      # one 27B build resident at a time
launchctl setenv OLLAMA_NUM_PARALLEL 1           # qwen35 serves one request at a time anyway (D-060)
launchctl setenv OLLAMA_CONTEXT_LENGTH 131072    # = [crews.local] num_ctx
launchctl setenv OLLAMA_FLASH_ATTENTION 1
launchctl setenv OLLAMA_KV_CACHE_TYPE q8_0
```

With Homebrew, put the same keys in `~/Library/LaunchAgents/sh.brew.ollama.plist` (`EnvironmentVariables`) and restart with `launchctl kickstart -k gui/$(id -u)/sh.brew.ollama`: `brew services restart` rebuilds the plist and drops them.

**Context and memory (D-060, D-066).** Every local Claude Code hit gets `CLAUDE_CODE_MAX_CONTEXT_TOKENS = num_ctx` (65,536 since D-066). Claude Code assumes 200k for a model it doesn't know and never compacts; past `num_ctx` Ollama drops the oldest turns, the task with them, and Qwen's template then fails every retry with 500 "no user query found in messages". On a 48 GB Mac Ollama gives the GPU 37.4 GiB; Qwen4-35B-A3B's MLX build (~36 GB) fits only with a 64k window, which is why D-066 halved it. The fallback `qwen3.8:27b` is a hybrid (mostly linear-attention) model with a small context cache (q8_0 at 128k measured 32 GB). Ollama doesn't run parallel requests for this architecture, so local lanes beyond one Capo and one agent only queue inside Ollama.

### 6.3 Models

| Purpose | Model | Notes |
|---|---|---|
| Local crew: Capo, Consigliere, Underboss agent | `qwen4:35b-a3b-nvfp4` since D-066 (Qwen4-35B-A3B, MoE with ~3B active parameters, MLX build, tools + thinking, run at a 64k window) | One model for every local role; per-role Modelfiles set `num_ctx` and temperature |
| Local fallback | `qwen3.8:27b` (MLX build since D-061; `-q4_K_M` and `-q8_0` kept) | Undo for D-066; see the research notes in `docs/research/` |
| Benchmark alternatives (optional) | `qwen3.8:27b`, `qwen3-coder:30b` | Compare on the replay benchmark (§18) |
| Embeddings (old jobs) | `nomic-embed-text` | Phase 7 |

Per-role Modelfile variants live in `config/modelfiles/`: `borgata-capo`, `borgata-consigliere`, `borgata-underboss`. Each bakes in `num_ctx`, temperature, and a minimal system prompt.

### 6.4 Claude Code on the local crew

Claude Code talks to Ollama through Ollama's Anthropic-compatible endpoint. The `local_ollama` crew builds this environment per hit:

```bash
ANTHROPIC_BASE_URL=http://localhost:11434
ANTHROPIC_AUTH_TOKEN=ollama
ANTHROPIC_API_KEY=""
claude -p ... --model borgata-capo
```

**Verify** against the current Ollama docs that the installed version supports this. Fallback: `claude-code-router` in front of Ollama.

The local crew also sets two fixed Claude Code switches that keep the prompt prefix stable for Ollama's cache (D-018).

The `claude` crew runs with normal auth and `--model opus` or opus. Local-crew variables must never leak into a Claude-crew hit: every crew builds its environment explicitly from an allowlist.

### 6.5 Docker

Application-layer services only (if any). Containers reach Ollama at `http://host.docker.internal:11434`. The Underboss, Capo hits and Ollama run natively.

---

## 7. Data model

### 7.1 Racket spec and optional manifest

A racket's fields are set when Don enlists it (§8.7). A racket *may* carry a manifest at `<racket_path>/.borgata/racket.yaml` with the same schema; if present, enlisting starts from it. Most rackets won't have one, so Borgata never needs to write into a racket repo.

```yaml
# EXAMPLE: a data-engineering racket using the example data_pipelines trade.
id: de-pipelines                 # slug, unique, immutable
name: Data Engineering Pipelines
trade: data_pipelines            # plugin (§5): generic | python | web | data_pipelines | ...
front: azure_devops              # plugin (§5): github | azure_devops
description: >
  New models and schema changes on an existing dbt + SQL migrations codebase.
priority: P2                     # default; Don can override on the Books
blessed: false                   # ignored: enlisted rackets are always unblessed
crew: local                      # default Capo crew: local | claude 
consigliere_crew: local          # the Consigliere's own model
allow_escalation: true           # may auto-escalate to the Claude crew
deadline: 2026-12-31             # optional

paths:                           # optional files in the repo, relative to racket root;
  context: .borgata/context.md   #   raw sources for the dossier (§7.4) if they exist
  rules:   .borgata/rules.md     # conventions, do/don't, definition of done

associates: []                   # e.g. [web_search, dev_db_readonly]

git:
  base_branch: develop
  branch_prefix: agent/          # keep neutral; visible to colleagues

vetting:                         # added to the trade's defaults; all must pass (§11)
  - name: dbt_build
    cmd: dbt build --target ci
  - name: sql_lint
    cmd: sqlfluff lint models/

capo_tools:                      # merged with config/capo/tools.toml defaults
  allow: ["Bash(dbt build *)", "Bash(sqlfluff lint *)"]
  deny: []

limits:
  capo_wall_clock_min: 45
  capo_retries_local: 2
  claude_budget_usd_per_job: 5
  consigliere_steps_per_tick: 25

old_jobs:                        # where to look for similar past work (§12)
  sources: [adf/pipeline/, src/Database/]
```

Unset `limits` fall back to the family defaults in `config/borgata.toml`. Unknown keys are rejected, and every path must stay inside the racket folder (checked after resolving symlinks).

Enlisting needs only `id`, `name`, `trade: generic`, `front`, and `git.base_branch`, and the Recruiter suggests all of them from the repo; everything else has defaults.

The Books show and edit the same fields. **The database is authoritative after enlisting**; a manifest only seeds it. `borgata sync <racket-id>` re-imports manifest changes explicitly.

### 7.2 SQLite schema (`data/borgata.db`, WAL mode)

Tables use family names; the glossary (§20) maps each to its plain meaning.

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

-- Projects.
CREATE TABLE rackets (
  id               TEXT PRIMARY KEY,
  name             TEXT NOT NULL,
  trade            TEXT NOT NULL,                   -- plugin name
  front            TEXT NOT NULL,                   -- plugin name
  description      TEXT,
  blessed          INTEGER NOT NULL DEFAULT 0,
  status           TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active','paused','sitdown','archived')),
  priority         TEXT NOT NULL DEFAULT 'P3' CHECK (priority IN ('P1','P2','P3','P4')),
  crew             TEXT NOT NULL DEFAULT 'local' CHECK (crew IN ('local','claude')),
  consigliere_crew TEXT NOT NULL DEFAULT 'local' CHECK (consigliere_crew IN ('local','claude')),
  allow_escalation INTEGER NOT NULL DEFAULT 1,
  deadline         TEXT,
  racket_path      TEXT NOT NULL,
  context_path     TEXT NOT NULL,
  rules_path       TEXT NOT NULL,
  dossier_path     TEXT NOT NULL,                   -- <racket>/.borgata/dossier/ (D-037)
  associates       TEXT NOT NULL DEFAULT '[]',      -- JSON array
  settings         TEXT NOT NULL DEFAULT '{}',      -- JSON: git, vetting, capo_tools, limits, old_jobs
  last_progress_at TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

-- Tasks.
CREATE TABLE jobs (
  id          TEXT PRIMARY KEY,
  racket_id   TEXT NOT NULL REFERENCES rackets(id),
  parent_id   TEXT REFERENCES jobs(id),
  title       TEXT NOT NULL,
  description TEXT,
  source      TEXT NOT NULL CHECK (source IN ('don','consigliere')),
  status      TEXT NOT NULL DEFAULT 'backlog' CHECK (status IN (
                'backlog','ready','in_progress','vetting','in_review',
                'done','blocked','sitdown','failed','cancelled')),
  priority    INTEGER NOT NULL DEFAULT 3,           -- 1 = highest, within racket
  critical    INTEGER NOT NULL DEFAULT 0,           -- forces Claude crew
  attempts    INTEGER NOT NULL DEFAULT 0,
  crew_used   TEXT,
  claimed_by  TEXT,
  claimed_at  TEXT,
  due_at      TEXT,
  branch      TEXT,
  pr_url      TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  done_at     TEXT
);
CREATE INDEX idx_jobs_racket_status ON jobs(racket_id, status);

-- Runs (Capo hits, Consigliere ticks, Underboss agent ticks).
CREATE TABLE hits (
  id            TEXT PRIMARY KEY,
  racket_id     TEXT REFERENCES rackets(id),
  job_id        TEXT REFERENCES jobs(id),
  role          TEXT NOT NULL CHECK (role IN ('consigliere','capo','underboss')),
  crew          TEXT CHECK (crew IN ('local','claude')),
  model         TEXT NOT NULL,
  session_id    TEXT,                               -- Claude Code session, for --resume
  turf_path     TEXT,                               -- git worktree
  pid           INTEGER,
  status        TEXT NOT NULL CHECK (status IN ('queued','running','succeeded','failed','timeout','killed')),
  started_at    TEXT,
  heartbeat_at  TEXT,
  ended_at      TEXT,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  cost_usd      REAL,
  exit_reason   TEXT,
  result        TEXT,                               -- JSON structured result
  log_path      TEXT
);
CREATE INDEX idx_hits_status ON hits(status);

-- Reports: Consigliere -> Underboss. Short, high level, no secrets, no sit-down details.
CREATE TABLE kickups (
  id         TEXT PRIMARY KEY,
  racket_id  TEXT NOT NULL REFERENCES rackets(id),
  kind       TEXT NOT NULL CHECK (kind IN ('progress','blocked','sitdown_required','done','risk','daily')),
  urgency    TEXT NOT NULL DEFAULT 'normal' CHECK (urgency IN ('low','normal','high')),
  summary    TEXT NOT NULL,
  metrics    TEXT,                                  -- JSON
  created_at TEXT NOT NULL
);

-- HITL requests. Detail visible on the racket page only.
CREATE TABLE sitdowns (
  id          TEXT PRIMARY KEY,
  racket_id   TEXT NOT NULL REFERENCES rackets(id),
  job_id      TEXT REFERENCES jobs(id),
  thread_id   TEXT NOT NULL,                        -- LangGraph thread to resume
  question    TEXT NOT NULL,
  options     TEXT,                                 -- JSON array of suggested answers
  context     TEXT,
  urgency     TEXT NOT NULL DEFAULT 'normal' CHECK (urgency IN ('low','normal','high')),
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','cancelled')),
  answer      TEXT,
  created_at  TEXT NOT NULL,
  answered_at TEXT
);

-- Structured memory, namespaced: 'racket:<id>' or 'underboss'.
CREATE TABLE dossier (
  namespace  TEXT NOT NULL,
  key        TEXT NOT NULL,
  value      TEXT NOT NULL,                         -- JSON
  updated_at TEXT NOT NULL,
  PRIMARY KEY (namespace, key)
);

-- Events: wake-ups for the Underboss engine (and, via it, the agents).
CREATE TABLE whispers (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  type        TEXT NOT NULL,                        -- job_added, hit_finished, sitdown_answered, flag_changed, order, ...
  racket_id   TEXT,
  job_id      TEXT,
  payload     TEXT,
  created_at  TEXT NOT NULL,
  consumed_at TEXT
);

-- Audit log: append-only record of every state change and agent action.
CREATE TABLE ledger (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL,
  actor      TEXT NOT NULL,                         -- don | underboss | underboss_agent | lookout | recruiter | consigliere:<racket> | capo:<hit>
  racket_id  TEXT,
  job_id     TEXT,
  action     TEXT NOT NULL,
  detail     TEXT
);

-- Notifications sent over the Wire.
CREATE TABLE wires (
  id         TEXT PRIMARY KEY,
  level      TEXT NOT NULL CHECK (level IN ('P1','info')),
  channel    TEXT NOT NULL,                         -- plugin name, or 'books'
  racket_id  TEXT,
  dedupe_key TEXT NOT NULL,
  message    TEXT NOT NULL,
  status     TEXT NOT NULL CHECK (status IN ('sent','suppressed','failed')),
  created_at TEXT NOT NULL
);
CREATE INDEX idx_wires_dedupe ON wires(dedupe_key, created_at);

-- Global state: lying_low, bank_spent_today, underboss_heartbeat.
CREATE TABLE family (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
```

Migrations live in `migrations/NNN_name.sql`, applied by `borgata db migrate`, each in one transaction with its ledger row; the applied version is tracked in `PRAGMA user_version`. The connection pragmas above are set by `borgata.db.connection`, not by the migration. All timestamps are ISO-8601 UTC.

**Atomic job checkout** (prevents double-dispatch):

```sql
UPDATE jobs
SET status = 'in_progress', claimed_by = :hit_id, claimed_at = :now, updated_at = :now
WHERE id = :job_id AND status = 'ready';
-- rowcount == 1 → claimed; 0 → someone else has it, skip.
```

### 7.3 LangGraph checkpoints

Stored in a **separate** file, `data/checkpoints.db`, via `SqliteSaver`, so graph internals never mix with the app schema. `thread_id = racket_id` for the Consigliere's main thread.

### 7.4 Dossier (racket knowledge base)

Each racket has a dossier: the knowledge base its Consigliere keeps so that every Capo starts with expert knowledge of the racket (business context, domain, architecture, decisions, gotchas, and for R&D rackets the experiments so far) without loading everything into context. It follows Karpathy's *LLM wiki* pattern: raw sources are compiled once into a linked markdown wiki that grows with every job, instead of being searched and re-read from scratch each time.

It lives **in the racket's folder, under `.borgata/`** (D-037), like `.claude/` for Claude Code: everything Borgata knows about a racket moves, archives and is deleted with it, and no other racket's process ever has it open. `.borgata/.gitignore` keeps `dossier/` and `local/` out of git (it ignores itself too, so a client repo shows no change); delete its `dossier/` line to share the knowledge base through git. The family's own state (the Books' database, the Underboss's dossier, logs, hit folders) lives in `~/.borgata/`.

```
<racket>/.borgata/
├── racket.yaml, rules.md, context.md   Optional config (§7.1): yours to commit or not.
├── local/          Machine state, never committed: index.db (facts, search index, vectors,
│                   old-jobs index) and checkpoints.db (the Consigliere's memory).
└── dossier/
    ├── raw/            Don's sources: business docs, specs, notes, papers. Read-only to every agent.
    └── wiki/       Kept by the Consigliere. Markdown, human-readable and human-editable.
        ├── index.md    Catalog: one line per page. The only page loaded at every muster.
        ├── log.md      Append-only: ingests, lint runs, decisions (parseable prefixes).
        ├── context.md  What the racket is for: business context, users, goals, constraints.
        └── …           One page per topic: modules, data flows, domain terms, decisions, gotchas, experiments.
```

Other raw sources are referenced, not copied: the racket repo (and its optional `context.md`/`rules.md`), git history, hit results and Capo `learnings`, sit-down answers, PR feedback, Underboss orders.

**Pages.** Small (about 1,500 tokens at most; split when bigger), with YAML frontmatter (`kind`, `summary`, `sources`, `updated`) and `[[page]]` links. Every claim cites its source (raw file, commit, hit id, sit-down id), so lint can find stale pages.

**Graph and search (derived, rebuildable).** On every write, code parses the pages into SQLite: page metadata, a link table (links and backlinks) and an FTS5 full-text index. The markdown is the source of truth; the index can be rebuilt from it at any time. Phase 7 adds local embeddings (`nomic-embed-text`, float32 vectors with brute-force cosine) for hybrid search (D-022).

**Operations** (ingest, query, lint):
- **Ingest:** at onboarding (§8.7), when Don adds a raw file (whisper `raw_added`), and in `wrap_up` after every job (hit result, `learnings`, PR feedback). The Consigliere reads the source, updates the few pages it affects, adds links, updates `index.md` and appends to `log.md`. Large or binary raw files (PDF, docx, …) are converted to text by code and ingested in chunks.
- **Query:** agents navigate instead of loading everything: `index.md` → `search_dossier` (BM25) → `read_page` → `page_neighbors` (links and backlinks). Useful answers are filed back as pages.
- **Lint:** weekly and after ingests. Code checks broken links, orphan pages, missing frontmatter, oversized pages, and pages whose sources changed since `updated`. The findings become a task for the Consigliere to fix contradictions and stale claims.

**Why not a graph database.** This design suits the local crew. Retrieval is deterministic (full-text search plus link walks) and works when the model is down. The model only reads small pages and writes prose through validated tool calls; it never has to generate Cypher or SQL, which a 27B model does unreliably. Context stays bounded however much the racket's knowledge grows. And it is just files plus SQLite, readable and editable by Don, with no extra service to run.

**Who uses it.**
- The **Consigliere** reads and writes it through its tools (§8.2.1).
- **Capos** get it read-only: the contract includes the pages the Consigliere picked, and the hit is launched with `--add-dir <dossier>` plus deny rules for writing there, so a Capo can follow links itself (its system prompt says "start at `wiki/index.md`"). Capos report what they learned in their result's `learnings` field; only the Consigliere writes pages.
- **Don** drops files into `raw/` (on the Books or in Finder) and may edit any page.

**Structured facts** (SQLite `dossier`, namespace `racket:<id>`): small machine-read state that isn't prose (current focus, known blockers, recent decision ids).

**Underboss dossier** (`<dossiers_root>/underboss/`, namespace `underboss`, owned by the Underboss agent): the same wiki pattern, with pages such as the cross-racket picture, orders given and why, and how Don likes things run. Its only sources are kick-ups, the Books' state and Don's input, so it never holds racket internals.

**Notebook** (`<dossiers_root>/notebook/`, namespace `notebook`): Jimmy's private notes about Don. Same wiki pattern. The scheduled Underboss tick, the Morning Word and orders never read or write it (§8.10).

**Guards (in code):** the namespace is bound when tools are built; links can't leave the namespace; Omertà scans every write; pages are size-capped; `raw/` is read-only to every agent; no secrets, ever.

---

## 8. Flows

### 8.1 Job lifecycle

```
backlog ──► ready ──► in_progress ──► vetting ──► in_review ──► done
               ▲          │               │             │
               │          ▼               ▼             ▼
               └──── failed/retry ◄── vetting fails  PR rejected → ready (with feedback)
                          │
                          ├──► blocked   (escalation exhausted)
                          └──► sitdown   (Don's decision needed)
```

`in_review` means a PR is open and waiting for Don. A job only reaches `done` when the front reports the PR merged.

### 8.2 Consigliere tick: agent in a guarded shell

The Underboss engine wakes a Consigliere when a whisper arrives for its racket (job added, hit finished, sit-down answered, flag changed, order from the Underboss agent) or on its scheduled tick.

The Consigliere is an LLM agent. LangGraph is only the **shell**: it loads state, runs the agent's tool loop, enforces budgets, pauses on the two interrupts, and saves checkpoints. Everything that must hold regardless of what the model says is enforced inside the tools.

```
wake(whisper)
   │
muster        deterministic: racket row, open jobs, recent hits, dossier index.md,
   │          resume value (hit result or Don's answer), pending Underboss orders → compact situation brief
   ▼
┌─► agent     LLM with the racket-scoped toolset bound; decides the next step
│     │
│     ├── tool calls ──► guarded tools ──► results back to agent ──┐
│     │                    send_capo    → interrupt() ⏸ (resumed with hit result + vetting report)
│     │                    call_sitdown → interrupt() ⏸ (resumed with Don's answer)
│     │                                                            │
└─────┴──────────────────────────────────────────────────────◄─────┘
      │ end_tick, or step/token/time budget exhausted
      ▼
wrap_up       ingest the tick's results into the wiki (§7.4), ensure a kick-up exists, ledger, checkpoint
```

Resume with `graph.invoke(Command(resume=value), config={"configurable": {"thread_id": racket_id}})`. Each tick is its own process, started by the engine (D-013); the tools node runs one tool call per step and interrupting tools record what they started, so resumes never repeat work (D-012).

#### 8.2.1 Toolset

All tools are constructed per tick with the racket bound in. None of them takes a `racket_id` argument, so the agent can't address another racket.

| Tool | Does | Guard (enforced in code) |
|---|---|---|
| `list_jobs(status?)` | Jobs for this racket | — |
| `read_job(job_id)` | Job detail, attempts, past hits, PR feedback | Job must belong to this racket |
| `search_dossier(query)` / `read_page(page)` / `page_neighbors(page)` | Find and read wiki pages, follow links and backlinks (§7.4) | Only this racket's dossier; size caps |
| `read_raw(file, range?)` | Read one of Don's raw sources (converted to text) | Only this racket's `raw/`; read-only |
| `read_facts(key?)` | Structured facts | Only this racket's namespace |
| `read_repo(path, range?)` / `grep_repo(pattern)` | Read-only look at the racket repo | Path resolved and confined to `racket_path`; size caps |
| `search_old_jobs(query)` | Closest past changes (§12) | This racket's index only (Phase 7) |
| `read_fact(key)` | A structured fact | This racket's namespace |
| `create_job(title, description, parent_id?, priority?)` | Add or split jobs (`source = consigliere`) | Max N new jobs per tick |
| `set_job_priority(job_id, priority)` | Reorder within the racket | Can't touch Don's `critical` flag |
| `send_capo(job_id, contract, crew, allowed_paths)` | Checkout job, write the contract, enqueue a Capo hit, **interrupt** | Atomic checkout; crew = max(request, floor) (§10); bank and attempt caps; contract passes Omertà scan |
| *(on resume)* | Returns hit result, diff summary, and the **vetting report**, which the shell always runs deterministically before the agent sees the result | Agent can't skip vetting |
| `open_pr(job_id, title, body)` | Push the job branch and open the PR via the front | Latest vetting passed on the branch's current HEAD; trade sit-down triggers need an answered sit-down for the job; branch prefix enforced; text passes Omertà |
| `retry(job_id, feedback, crew)` | Re-send the Capo with the failure output (Phase 5 adds `--resume`) | Counts as an attempt (cap 4); crew rules (§10) |
| `mark_blocked(job_id, reason)` | Give up on a job | Kicks up `blocked` |
| `call_sitdown(job_id?, question, options, urgency)` | Create a sit-down, **interrupt** | Question and context stay on the racket page |
| `update_page(page, content, sources)` / `set_fact(key, value)` | Write or split a wiki page (index, links and log updated by code), or a structured fact | Omertà scan; page size cap; links stay in the namespace; `raw/` can't be written |
| `kick_up(kind, summary, urgency)` | Report to the Underboss | Length cap; Omertà scan; no sit-down details |
| `end_tick(summary)` | Finish the tick | — |

#### 8.2.2 Guards and budgets

- **Budgets per tick** (manifest `limits`, family defaults in `config/borgata.toml`): max tool calls (e.g. 25), max model tokens, wall clock. Hitting one goes straight to `wrap_up`; repeated budget exhaustion kicks up `risk`.
- **Crew floor:** computed in code from §10 plus the trade's `crew_floor`. The agent can ask for a stronger crew, never a weaker one.
- **Mandatory sit-downs:** the trade's `sitdown_triggers` (e.g. diff touches shared-schema paths) and escalation exhaustion on a critical job make `open_pr` refuse until Don has answered a sit-down for that job.
- **Every tool call is written to the ledger** with its arguments (secrets redacted) and result status.

#### 8.2.3 Prompting

- System prompt: `config/consigliere/prompts/system.md` + the dossier conventions (`config/consigliere/prompts/dossier.md`) + the trade's `contract_hints()` + the racket's `rules.md`. Context, dossier and code come in **through tools**, not dumped into the prompt.
- The contract written by `send_capo` follows a template (`config/consigliere/prompts/contract.md`): goal, acceptance criteria, allowed paths, the relevant dossier pages, closest old jobs, vetting that will run.

#### 8.2.4 Deterministic fallback

If the model is unreachable, or returns invalid tool calls twice in a row, the shell switches to a fixed policy for that tick: pick the highest-priority `ready` job (priority → deadline → age), fill the contract template mechanically, `send_capo` on the floor crew, and on resume open the PR only if vetting passed; otherwise retry/escalate per §10. The fallback is logged and kicked up as `risk`.

### 8.3 Capo hit

1. Create turf: `git worktree add <turf_root>/<racket>/<job> -b <branch_prefix><job-id> <base_branch>`. `turf_root` (default `~/.borgata/turf`) must be outside every git repo, or Claude Code would load a parent `CLAUDE.md`; the dispatcher refuses otherwise. A retry reuses the turf.
2. Create the **hit folder** `data/hits/<hit-id>/`, outside the turf so nothing in it can end up in the racket's commits: `contract.md`, `mcp.json` (generated from the racket's associates), a **read-only snapshot of the dossier** (the real dossier can't be changed whatever the Capo's tools allow; removed after the hit), `output.json`, `stderr.log`.
3. Ask the chosen crew plugin for its explicit environment and args (§6.4).
4. Launch (from the hit's runner process), with the contract on stdin (variadic flags such as `--add-dir` would swallow a positional prompt):

```bash
claude -p < "$HIT/contract.md" \
  --model "$MODEL" \
  --output-format stream-json --verbose \   # progress for stall detection; the last event is the result
  --permission-mode acceptEdits \
  --setting-sources project \         # the racket's own settings; not Don's user-level rules
  --allowedTools "Read Edit Write Glob Grep Bash(git *) Bash(pytest *) ..." \
  --disallowedTools "Bash(git push *) Bash(curl *) Bash(rm -rf *)" \
  --mcp-config "$HIT/mcp.json" --strict-mcp-config \
  --add-dir "$HIT/dossier" \          # read-only snapshot
  --append-system-prompt "$(cat <borgata>/config/capo/system.md)" \
  --json-schema '{status, summary, learnings}' \
  --max-budget-usd "$BUDGET"          # Claude crew only
```

5. The Underboss enforces the wall-clock timeout and stall detection on the subprocess (§9).
6. On exit: store `session_id`, tokens, cost and structured result (including `learnings`) in `hits`; whisper `hit_finished`.
7. The job moves to `vetting` if the hit succeeded, else `failed`; both count as an attempt.
8. Turf is kept until the job reaches `done` or `cancelled`, then removed.

Before launching, code checks that the racket is blessed and active, the family isn't lying low, and the job is open, and clamps the requested crew to the floor (§10). Don's manual `borgata send capo` may start a `backlog` job; the engine only takes `ready` ones.

**Never** use `--dangerously-skip-permissions`. Per-racket additions come from `capo_tools` in the manifest and are merged with the defaults in `config/capo/tools.toml`. Verify flags against `claude --help` for the installed version.

Retries use `--resume <session_id>` with the vetting failure output, so the Capo keeps its context instead of starting cold.

### 8.4 Sit-down (HITL)

1. The Consigliere calls a sit-down: ambiguous requirement, irreversible change, a trade sit-down trigger, conflicting rules, or escalation exhausted on a critical job.
2. The tool writes `sitdowns` (question, options, context), sets the job to `sitdown` and the racket status to `sitdown` if it can't progress, kicks up `sitdown_required` with urgency, then interrupts.
3. The Underboss sees only "racket X needs a decision, urgency high". The Books' home page shows a badge; the racket page shows the question.
4. Don answers on the racket page. The Books write the answer and whisper `sitdown_answered`.
5. The Underboss resumes the Consigliere thread with the answer. The decision goes into `decisions.md`.

### 8.5 Escalation

See §10 for the rules. Every escalation is written to the ledger and summarised in the next kick-up.

### 8.6 P1 over the Wire (rule-based)

The Underboss engine evaluates these rules every tick. The Underboss agent only writes the message text, with a time limit; a template is the fallback, so a slow or broken model never delays a P1.

| Rule | Default |
|---|---|
| Underboss heartbeat stale (checked by the Lookout) | > 5 min |
| Database unwritable or disk nearly full | immediate |
| Sit-down open on a **P1** racket | > 4 h |
| Critical job failed on the Claude crew | immediate |
| Forbidden action attempted (push to protected branch, denied tool loop, guard violation loop) | immediate |
| Omertà: secret detected in a diff, contract, dossier or kick-up | immediate |
| Bank empty (Claude daily budget) with P1 jobs pending | immediate |
| P1 racket deadline at risk (open jobs, deadline < 48 h) | once/day |

- **Wording:** a fired P1 waits at most `p1_word_s` (30 s) for the agent's words, then the template goes out (D-016).
- **Channels:** Wire plugins. Default iMessage via `osascript`; optional FaceTime Audio ring for the "wake me" subset (Lookout, DB, Omertà).
- **Dedupe:** same `dedupe_key` suppressed for 6 h (configurable).
- **Failed sends:** a P1 whose wire failed is retried, never dropped, after 5, 10, 20 … minutes (`wire.retry_minutes`, doubling, capped at the dedupe window), so a dead channel doesn't re-fire and re-word it every loop (D-064).
- **Fallback:** if the primary channel fails, retry, then use the next channel (e.g. `ntfy`). The Lookout uses its own minimal sender so it doesn't depend on the Underboss.
- Everything that isn't P1 goes to the Books only.

### 8.7 Recruiter (enlisting rackets)

Don adds rackets; Borgata never picks up a folder on its own.

1. **Add.** Don pastes a repo path on the Books' home page (or runs `borgata enlist <path>`) and presses enter.
2. **Survey** (code). The path must be the root of a git repository. The Recruiter drafts the fields: `id` and `name` from the folder, `front` = `local` (nothing is pushed until Don picks the git host detected from `origin`, e.g. github.com → `github`, in Settings; D-035), `base_branch` from `origin/HEAD` (else the current branch), `trade` (`generic` unless the repo has a manifest or a registered trade recognises it). If the repo has a `.borgata/racket.yaml` (§7.1), that is the draft.
3. **Confirm.** The Books show the draft as a form; Don fixes anything and confirms. Anything survey couldn't work out (e.g. an unknown git host) must be picked.
4. **Enlist** (code). The Recruiter validates the fields, checks that the `trade` and `front` plugins exist and that the id and folder aren't already registered, registers the racket with `blessed = 0`, creates its dossier skeleton under the racket's git-ignored `.borgata/` (§7.4), writes the ledger, and opens the racket page. No tracked file in the racket repo changes.
5. **Brief the family.** On the racket page Don sets flags and drops business docs into the dossier's `raw/`.
6. **Bless.** When Don blesses the racket, the Consigliere's first job is **onboarding**: survey the repo and `raw/`, build the first wiki pages (`context.md`, architecture, domain terms, open questions), and call a sit-down for anything it can't work out. Normal jobs follow.

**An agent never starts work because a folder appeared, and a racket's own manifest can't bless it.**

**Daily check** (launchd, 07:00, also `borgata recruit`): rackets whose folder or git repo is gone are marked `archived`, not deleted.

### 8.8 Morning Word (daily briefing)

- Written each morning by the Underboss agent from the last 24 h of kick-ups, hits and job transitions, plus its own dossier (so it can say what changed since yesterday).
- Content: what got done per racket, what's in progress today, open sit-down count per racket (no details), risks, bank spend.
- Shown on the Books' home page. Not sent over the Wire (P1 only).

### 8.9 Underboss agent tick

The engine wakes the agent: each morning (Morning Word), when a kick-up is `blocked`, `risk`, `sitdown_required` or urgency `high`, after a P1 fires (to word it), when Don asks a question on the Books (`questions.channel = 'books'`), and every 4 h otherwise. An open Audience question is not one of these; it takes its own turn (§8.10) and does not reset this schedule. On a shared agent lane, a tick with no P1 to word waits while a woken Consigliere on the same crew is waiting (e.g. Don just added a job); its reasons hold for the next loop (D-065). Same guarded-shell pattern as the Consigliere (§8.2): `muster → agent ⇄ guarded tools → wrap_up`, with checkpoints in `data/checkpoints.db` under `thread_id = "underboss"`.

| Tool | Does | Guard (enforced in code) |
|---|---|---|
| `roll_call()` | Rackets with status, flags, job counts by status, running hits, bank spend | No job descriptions, no racket context |
| `read_kickups(racket?, since?, kind?)` | Kick-ups | — |
| `search_dossier` / `read_page` / `update_page(...)` | Its own dossier wiki (§7.4) | `underboss` namespace only; Omertà scan; page size cap |
| `send_order(racket_id, text, urgency)` | Whisper an **order** to one Consigliere, shown in its next muster (e.g. "deadline Friday: finish the export job first") | Length cap; Omertà scan; ledgered; the Consigliere treats it as input, and its own guards still apply |
| `wake_consigliere(racket_id)` | Run that Consigliere's tick early | Concurrency limits still apply |
| `pause_racket` / `resume_racket(racket_id, reason)` | Stop or restart new work for one racket | Can't bless/unbless; Don can override |
| `boost_racket(racket_id, hours)` | Temporary queue boost | Can't change Don's priority flags |
| `raise_family_sitdown(question, options, urgency)` | Ask Don something at family level (table `family_sitdowns`, home page) | Can't include racket internals it never saw |
| `write_morning_word(text)` / `word_p1(wire_id, text)` | Publish the briefing / fill a fired P1's text | Can't create, suppress or delay a P1 |
| `web_search` / `web_read` | Look up the live web, then read one public https page | Only while Don has an open question; Omertà on the query and the page; at most 4 lookups a turn; the query leaves the machine |
| `end_tick(summary)` | Finish | — |

Budgets and fallback as for the Consigliere. If the model is down, the engine carries on alone: templated Morning Word, templated P1 text, no orders. `answer_don` refuses a row whose channel is `audience`.

### 8.10 Audience

Don holds an Audience with Jimmy, the Underboss's name: always-on listening, one question, one answer. Jimmy has his own spec, decisions and roadmap in [`docs/jimmy/`](jimmy/README.md), so he can move and grow apart from the coding family. What the family guarantees him: an Audience turn is a hit with `role = 'underboss'` on the one agent lane, his tools are guarded in code, his notebook is a dossier namespace the scheduled tick cannot read, and he never reads a racket's dossier or turf.

---

## 9. Underboss rules (loop management)

All values configurable in `config/borgata.toml`.

| Rule | Default | Action |
|---|---|---|
| Engine tick | 10 s | Heartbeat, reconcile lost hits, consume whispers, stall checks, Bank, dispatch |
| Underboss agent scheduled tick | every 4 h, plus events (§8.9) | Wake the agent |
| Max concurrent Capo hits, local crew | 1 | Queue the rest (one GPU; D-002) |
| Local agent lane (Consigliere/Underboss ticks on the local crew) | 1 | Runs alongside the local Capo in Ollama's second slot (D-002) |
| Max concurrent Capo hits, Claude crew | 3 | Queue the rest |
| Max concurrent Consigliere ticks | 2 | Queue the rest |
| Capo wall-clock limit | 45 min | Kill, mark `timeout`, count as failed attempt |
| Stall detection | no stream-json output and no turf file change for 10 min | Kill, mark `timeout` |
| Reconcile (every tick) | `running` hit whose runner process is gone (crash, reboot) | Mark `killed` (lost), job back to `ready`, no attempt counted |
| Upgrade | P2–P4 local hit queued > 20 min while the local lane is busy | Move to Claude if the Bank is open, weekly use < 70% and escalation allowed (D-003) |
| Direct dispatch (until Phase 3) | `direct_dispatch = true` | Engine sends ready/backlog jobs itself at the floor crew (D-007) |
| Consigliere scheduled tick | every 2 h per blessed racket | Also woken by whispers |
| Starvation guard | ready jobs not dispatched for 6 h | Boost racket in the queue |
| Stale racket | no progress for 24 h with open jobs | Kick up `risk` |
| The Bank (Claude weekly allowance) | Claude Code's own `rate_limit_event` (seven-day utilization, reset time) | Closed at ≥ 95% or on a limit rejection; reopens at the reset. While closed: no upgrades, optional Claude work runs locally, Claude-floor work waits; P1 if P1 work is waiting (D-004) |
| Lay low (global pause) | `borgata lay-low` or Books toggle | Stop dispatch; running hits finish, or are killed with `--now` |
| Stop / start (free the laptop) | `borgata stop` / `borgata start` | Stop pauses everything and shuts the daemons down (Lookout and the Audience quiet); start resumes, interrupted Capos continue their sessions (D-023) |
| Racket pause | Books toggle or Underboss decision | No new work for that racket |

**Queue ordering:** racket priority (P1 first) → job priority → deadline → age. The starvation guard lets a P4 racket progress eventually.

---

## 10. Crew routing and escalation

Code computes the **crew floor** for every hit. The Consigliere may request a stronger crew, never a weaker one.

| Situation | Crew floor |
|---|---|
| Default | Local |
| Racket priority P1 | Claude (Opus) — `config/underboss/priorities.md` (D-003) |
| Racket `crew = claude` | Claude  |
| Job `critical = 1` | Claude  |
| Trade `crew_floor` returns claude (e.g. architecture or shared-schema paths) | Claude  |
| Trade `sitdown_triggers` match the diff | Sit-down required before PR |
| Local crew failed (hit or vetting) `capo_retries_local` times | Claude if `allow_escalation`, else `blocked` + sit-down |
| Claude crew failed twice | `blocked` + sit-down raised by code (D-015); P1 if job is critical. Don's answer restarts the count |
| Bank closed (D-004) | Optional Claude requests run locally; Claude-floor jobs wait in the queue |

**Example (data_pipelines trade):** changes under shared-schema paths or pipeline schedules set the floor to Claude *and* require a sit-down before PR.

Every crew decision is recorded on the hit (`crew`, `model`) and the job (`crew_used`), so the benchmark can measure how often escalation happens and whether it pays off.

---

## 11. Vetting

A job passes vetting when every step for its racket passes on the Capo's turf. Vetting runs as plain subprocesses from the shell after every hit, not as LLM calls, and its report is handed to the agent.

**Family-wide (always on, trades can't remove):**
- **Omertà:** secret scan (`gitleaks`) on the diff.
- **Scope:** files touched are within the paths the contract allowed.
- **Commit hygiene:** conventional message, branch naming.

**From the trade** (examples):
- `generic`: whatever `vetting:` commands the manifest lists.
- `python`: ruff, pyright, pytest.
- `web`: lint, type check, unit tests, build, optional Playwright smoke test.
- `data_pipelines` (example): `dbt build` against a CI target, SQL lint, optional schema compare against a dev target (associate-gated), convention check against old jobs.
- AI rackets: unit tests plus the racket's eval suite with a pass threshold.

**From the manifest:** extra `vetting:` commands, appended.

Vetting output (trimmed) goes back to the Capo on retry via `--resume`.

---

## 12. Old jobs (similar past work)

In many rackets, new jobs resemble work already in the codebase. Handing the Capo the closest past implementations is one of the biggest accuracy levers.

- **v1 (lexical):** index `git log` (message, files touched, diff stats) and the manifest's `old_jobs.sources` (defaulting to the trade's). Match job title/description with ripgrep and keyword scoring. Return the top 3 past commits and file paths.
- **v2 (semantic):** embed commit messages and file summaries with `nomic-embed-text` via Ollama, stored as float32 BLOBs in a per-racket table and scored with brute-force cosine. Hybrid score = 0.6 × lexical + 0.4 × semantic; results under 0.2 dropped (D-019).
- The Consigliere pulls these with `search_old_jobs` and includes the relevant ones in the contract: "These past changes are the closest examples. Match their structure, naming and parameterisation unless the job says otherwise."
- The index is per racket and never crosses rackets.

---

## 13. The Books (kanban web app)

FastAPI + Jinja2 + HTMX, live updates over Server-Sent Events. Reads and writes the same SQLite. Local only (bind to `127.0.0.1`); remote access later via Tailscale if needed.

**Home (the Underboss view)**
- **Add racket:** a path box. Enter runs the survey and shows the draft form; confirming enlists the racket (unblessed) and opens its page (§8.7). Empty until the first racket is added.
- Morning Word.
- One row per racket: priority, status, blessed, crew, deadline, and three columns: **Done today · In progress · Upcoming**.
- Badges: sit-downs open (count only), blocked, stale, running hits.
- Family controls: lay low, bank spend today vs budget.

**Racket page (the Consigliere view)**
- Flags: blessed, priority, crew, consigliere crew, allow escalation, deadline, associates. Edits whisper `flag_changed`.
- Paths: racket, dossier (read-only display, links open in editor).
- Job list with an **Add job** form (source = `don`; whispers `job_added`).
- Open sit-downs with question, context, options and an answer box.
- Recent hits: crew, model, duration, cost, result, log link, PR link.
- Consigliere tick log: the agent's tool calls per tick (from the ledger).
- Dossier: upload or drop files into `raw/` (whispers `raw_added`); browse and edit wiki pages with their links and backlinks; last lint findings.

**Hits page:** all running and queued hits across rackets, with kill buttons.

Design inspiration: Paperclip's board and ticket UI (MIT). See §21.

---

## 14. Security, safety, enterprise

- **Branch protection server-side.** Branch policies on the base and main branches require Don's approval. Agents can't bypass this regardless of prompts.
- **Agent identity.** A dedicated least-privilege token/identity per front: code read/write on job branches, PR create. No pipeline-run or release permissions.
- **Secrets** in the macOS Keychain (`keyring`), never in manifests, dossiers, contracts, kick-ups or logs. Omertà runs on every diff and on everything the Consigliere writes.
- **Data locality.** Racket code and data are processed locally (local crew) or through the approved Claude tier only. Associates that send anything off-machine (web search etc.) carry `egress = true` in `associates.toml` and are off by default.
- **Tool permissions** enforced by Claude Code allow/deny lists, `--strict-mcp-config`, and Consigliere tool guards, never by prompt alone.
- **Lay low.** `borgata lay-low --now` stops dispatch and kills all hits. Also on the Books.
- **Ledger.** Every action by every actor is written to the ledger.
- **Policy check before 24/7 operation** (for any racket that belongs to an employer or client):
  - Confirm the Claude Code terms in use allow unattended headless use.
  - Confirm policy on agent-authored commits and PRs in those repos.
  - Confirm running third-party OSS (LangGraph, MCP servers) against those repos is acceptable.

---

## 15. Repository layout

```
borgata/
├── CLAUDE.md
├── docs/
│   └── PROJECT.md                 # this file
├── pyproject.toml
├── config/
│   ├── borgata.toml               # family settings (§9 defaults, paths, bank)
│   ├── associates.toml            # associate registry → MCP configs, egress flags
│   ├── underboss/
│   │   ├── rules.md
│   │   ├── priorities.md
│   │   └── don.md
│   ├── underboss/prompts/         # system.md, morning_word.md, p1.md
│   ├── consigliere/
│   │   └── prompts/               # system.md, contract.md
│   ├── capo/
│   │   ├── system.md              # appended system prompt for every Capo
│   │   ├── contract.md            # contract template
│   │   └── tools.toml             # default allow/deny lists
│   └── modelfiles/
│       ├── borgata-capo.Modelfile
│       ├── borgata-consigliere.Modelfile
│       └── borgata-underboss.Modelfile
├── made_men/                      # family-wide subagents → installed to ~/.claude/agents/
│   ├── git-operator.md
│   ├── test-writer.md
│   └── sql-reviewer.md
├── migrations/
│   └── 001_init.sql
├── src/borgata/
│   ├── cli.py                     # typer: enlist, recruit, bless, sync, db, send, lay-low, resume, roll-call
│   ├── config.py                  # pydantic-settings
│   ├── db/                        # connection, repositories, migrations runner
│   ├── manifest.py                # racket spec schema + optional racket.yaml loader
│   ├── recruiter.py               # survey, enlist, daily check
│   ├── dossier.py                 # dossier folders on disk (wiki tools live with each agent)
│   ├── underboss/
│   │   ├── engine/                # NO LLM IMPORTS (enforced by test)
│   │   │   ├── loop.py
│   │   │   ├── queue.py
│   │   │   ├── rules.py           # §9 loop rules
│   │   │   └── p1.py              # §8.6 P1 rules
│   │   └── agent/
│   │       ├── shell.py           # same guarded-shell pattern as the Consigliere
│   │       ├── tools/
│   │       ├── guards.py
│   │       ├── morning_word.py
│   │       └── p1_wording.py
│   ├── lookout.py                 # NO LLM IMPORTS
│   ├── consigliere/
│   │   ├── shell.py               # LangGraph graph: muster → agent ⇄ tools → wrap_up
│   │   ├── state.py
│   │   ├── agent.py               # model binding, prompt assembly
│   │   ├── tools/                 # one module per tool group; racket bound at construction
│   │   ├── guards.py              # crew floor, sit-down triggers, budgets, caps
│   │   ├── fallback.py            # §8.2.4 deterministic policy
│   │   └── dossier.py
│   ├── capo/
│   │   ├── dispatcher.py
│   │   ├── turf.py                # git worktrees
│   │   ├── crew_floor.py          # §10 floor + clamp (shared with the Consigliere's guards)
│   │   └── contract.py
│   ├── vetting/
│   │   ├── runner.py
│   │   ├── omerta.py
│   │   └── scope.py
│   ├── old_jobs/
│   ├── plugins/
│   │   ├── protocols.py           # Trade, Crew, Front, WireChannel, VettingStep
│   │   └── registry.py            # built-ins + entry points
│   ├── trades/                    # generic.py, python.py, web.py, data_pipelines.py (example)
│   ├── crews/                     # local_ollama.py, claude.py (explicit env builders)
│   ├── fronts/                    # github.py, azure_devops.py
│   ├── wire/                      # sender.py + channels: imessage.py, facetime.py, ntfy.py
│   ├── associates/
│   │   └── mcp_config.py
│   └── books/
│       ├── app.py
│       ├── sse.py
│       └── templates/
├── launchd/                       # plists: underboss, lookout, books, recruiter
├── bench/                         # replay benchmark (§18)
├── data/                          # gitignored: borgata.db, checkpoints.db, logs/, dossiers/
└── tests/
```

**Dependency direction:** `underboss`, `consigliere`, `capo`, `vetting` and `books` import from `plugins.protocols` and the registry only; they never import a concrete module under `trades/`, `crews/`, `fronts/` or `wire/` directly. A test enforces this alongside the no-LLM-imports test for `underboss/engine/` and `lookout.py`.

---

## 16. Tech stack

| Area | Choice |
|---|---|
| Language | Python 3.12+ |
| Packaging | `uv` |
| Consigliere shell | `langgraph`, `langgraph-checkpoint-sqlite` |
| LLM clients (Consigliere, Underboss agent) | `langchain-ollama` (`ChatOllama`, tool calling); `langchain-anthropic` when either runs on the Claude crew (see §19) |
| Validation / config | `pydantic` v2, `pydantic-settings`, `PyYAML` |
| Web (the Books) | `FastAPI`, `Jinja2`, `HTMX`, SSE |
| DB | stdlib `sqlite3` (WAL), plain SQL migrations; `sqlite-vec` in Phase 7 |
| CLI | `typer` |
| Logging | `structlog` (JSON) |
| Quality | `pytest`, `ruff`, `pyright` |
| Scheduling | `launchd` |
| Wire channels | `osascript` (iMessage, FaceTime), `ntfy` |
| Capo workers | Claude Code CLI (headless), Ollama |

---

## 17. Build phases

Each phase ends with its acceptance criteria met and tests green. Don't start a phase before the previous one is accepted.

**Phase 0 — Foundation**
Repo skeleton, config, migrations, racket spec schema, plugin protocols + registry (with `generic` trade), Recruiter (survey, enlist, daily check, dossier skeleton), CLI (`enlist`, `recruit`, `bless`, `db migrate`, `roll-call`).
✅ `borgata enlist <path>` registers a test repo unblessed with its dossier skeleton and writes nothing into the repo; invalid input (not a repo, unknown plugins, duplicate id or folder, escaping paths) is refused with the reason; `recruit` archives vanished rackets; `roll-call` lists rackets; dependency-direction and no-LLM tests pass.

**Phase 1 — Capo dispatcher**
Turf, contract file, crew plugins (`local_ollama`, `claude`), headless launch, result capture, hit logging. Manual trigger: `borgata send capo <job-id> --crew local|claude`.
✅ The same small job runs on both crews; session id, tokens, cost and result are stored; turf is isolated; env tests prove no local-crew variables leak into Claude-crew hits.

**Phase 2 — Underboss engine**
Whisper consumption, queue ordering, atomic checkout, concurrency limits, timeouts, stall detection, pause/resume, lay low, launchd plist, heartbeat.
✅ Kill a hit mid-way, reboot the Mac: state is correct afterwards; no job is double-dispatched under a concurrency test.

**Phase 3 — Consigliere**
Guarded shell with SQLite checkpoints, toolset and guards from §8.2, both interrupts, deterministic fallback, kick-ups. Dossier wiki (§7.4): page/link/FTS index, ingest, lint, onboarding job, read-only dossier for Capos.
✅ End-to-end on a test repo: Don adds a job → agent sends a Capo → vetting → PR opened. A sit-down pauses the graph and resumes correctly. Guard tests: the agent can't open a PR with failing vetting, can't go below the crew floor, can't read outside its racket, and falls back deterministically when the model returns garbage.

**Phase 4 — The Books**
Home, racket page, hits page, SSE live updates, flag editing, add job, sit-down answering, tick log, Add racket (survey → form → enlist), dossier `raw/` upload and wiki viewer.
✅ Everything in §13 works against live data.

**Phase 5 — Vetting and escalation**
Vetting runner, trade vetting sets, retry with `--resume`, escalation rules from §10, bank tracking.
✅ A deliberately failing job retries locally, escalates to Claude, then blocks and calls a sit-down, each step visible on the Books.

**Phase 6 — Underboss agent, P1 and the Wire**
Underboss agent shell, tools and dossier; Morning Word; orders to Consiglieres; P1 rules, Wire channels, dedupe, Lookout.
✅ Each P1 rule in §8.6 fires in a test, including with the agent's model down; duplicates are suppressed; stopping the engine triggers the Lookout P1; an order from the Underboss reaches the right Consigliere and nowhere else.

**Phase 7 — Associates and old jobs**
Associate registry, generated MCP config, `--strict-mcp-config` enforcement; lexical then semantic old-job retrieval; embeddings for dossier search.
✅ A racket without an associate can't use it; contracts include relevant past work.

**Phase 8 — Replay benchmark**
Harness from §18. Can also be used earlier to baseline Paperclip.
✅ One command produces a comparison report.

---

## 18. Replay benchmark

Any racket with a history of completed jobs provides ground truth.

1. Pick 5–10 completed jobs of different kinds (e.g. new feature, schema change, parameter change, bug fix).
2. For each, record the commit *before* the change and write the job description as Don would have.
3. Run each configuration from that base commit on clean turf.
4. Score automatically:
   - Vetting passes.
   - Convention match versus the real historical change (files touched, naming, structure).
   - Human interventions needed.
   - Wall time, tokens, Claude spend, escalations.
5. Configurations to compare:
   - Plain Claude Code, local crew only.
   - Plain Claude Code, Opus or opus.
   - Paperclip baseline (optional).
   - Borgata (Consigliere + vetting + old jobs), escalation on.
   - Consigliere on local vs Claude crew.
   - Model variants: `qwen4:35b-a3b-nvfp4` vs `qwen3.8:27b` (D-066).

Output: `bench/reports/<date>.md` with a table per job and totals.

Run: `uv run borgata bench run bench/cases.example.yaml [--configs plain_local,borgata_local]`. Cases file format and configurations: `src/borgata/bench/cases.py`; design: D-020.

---

## 19. Open questions and things to verify

- [x] Local model: `qwen3.8:27b` (installed). Smoke test 2026-09-24: headless Claude Code through Ollama's Anthropic endpoint fixed a one-line bug and added a function correctly in ~95 s, ~75 s of it prompt processing (~22k-token system prompt).
- [x] Headless result shape (Claude Code 2.1.282): `--json-schema` works on the local crew too (`structured_output`); `total_cost_usd` is an estimate for local models (`costBasis: unknown`), so the local crew reports 0.
- Data point 2026-09-24: a dev job delegated to `qwen3.8:27b` (two CLI commands + tests) ran 14 turns / 9 min and died on `response exceeded the 32000 output token maximum` with no changes. Claude Code reported `subtype: success` with `is_error: true`, so the dispatcher treats a hit as succeeded only with `is_error` false and a structured result.
- Phase 1 acceptance 2026-09-24, same one-line fix on both crews: Claude (`opus`) 20 s, 96k input tokens, $0.20; local (`qwen3.8:27b`) 12 min, 170k input tokens, $0. Both committed the fix with a structured result. The default 45-min wall clock suits local hits; parallel local hits will be prompt-processing bound (§6.2).
- First real replay 2026-09-25 (`bench/reports/`, job: add `job add`/`job list` CLI): plain local 1634 s vetted; plain Claude 104 s vetted, $0.49; Borgata with Qwen as Consigliere 1503 s → PR, vetting passed, wrote a dossier page; Borgata fallback 1325 s → PR. All local runs $0. Convention match was low (4–12%) because the real commit also touched unrelated files; prefer single-purpose commits as cases.
- [ ] Qwen reliability as a Capo on real jobs, and as a tool-calling Consigliere/Underboss agent; measure in the benchmark.
- [x] Ollama 0.34.2 serves the Anthropic-compatible endpoint (`/v1/messages`); no router needed.
- [x] Memory headroom (2026-10-29): Q8_0 at 128k is 32 GB, 100% GPU; Ollama serves this architecture one request at a time (D-060). The MLX build is 18 GB and the fastest measured (D-061).
- [x] How a Claude-crew Consigliere or Underboss agent authenticates: Keychain API key via `langchain-anthropic`, else the tick runs on the local crew (D-011). Capo hits use Claude Code's own auth.
- [ ] Right default for the per-tick step budget (start at 25; tune from tick logs).
- [ ] Terms for unattended headless Claude Code use, and policy on agent-authored PRs, for each racket owner.
- [ ] Which front (git host) each racket uses.
- [ ] How a racket's `.borgata/` is backed up (D-037: it lives in the racket folder, git-ignored; `git clean -x` would delete it). It may hold business documents.
- [ ] Which converter turns raw PDFs/docx into text for ingest (e.g. `markitdown` or `pandoc`), and page-size and lint thresholds.
- [ ] Whether existing external alerting daemons stay separate (default: yes) or feed into Borgata as read-only sources.
- [ ] Later: whether to expose the Consigliere as a Paperclip adapter instead of running our own Books.

---

## 20. Glossary

| Family term | Plain meaning |
|---|---|
| Borgata | The whole system (the family) |
| Don | The human owner |
| Underboss | Top of the family: deterministic engine + agent with its own dossier. His name is Jimmy |
| Jimmy | The Underboss's name. Don addresses him that way; the role stays Underboss |
| Audience | One spoken question and answer with Jimmy (§8.10) |
| Notebook | Jimmy's private notes about Don · namespace `notebook` |
| Order | An instruction from the Underboss agent to one Consigliere |
| Consigliere | Per-racket agent (PM/architect) |
| Capo | One Claude Code headless run for one job |
| Soldier | Any subagent a Capo spawns |
| Made man | A named, reusable subagent defined in a file |
| Associate | Optional per-racket tool (MCP server) |
| Lookout | Watchdog for the Underboss engine |
| Recruiter | Enlists the rackets Don adds; daily check archives vanished ones |
| Enlist | Register a racket from its path, unblessed |
| Racket | A managed project (a git repo Don enlisted) · table `rackets` |
| Blessed | Enabled by Don · column `blessed` |
| Trade | Project-type plugin (vetting, crew floor, sit-down triggers) |
| Crew | Model backend / tier plugin: `local` (Qwen via Ollama) or `claude`  |
| Front | Git host plugin (GitHub, Azure DevOps, …) |
| Job | A task · table `jobs` |
| Hit | One run of an agent (Capo, Consigliere tick, Underboss agent tick) · table `hits` |
| Contract | The brief handed to a Capo |
| Turf | A Capo's git worktree |
| Kick-up | A report from a Consigliere to the Underboss · table `kickups` |
| Sit-down | A HITL request waiting for Don · table `sitdowns` |
| Dossier | A racket's knowledge base: `raw/` sources + a linked markdown wiki · `<racket>/.borgata/dossier/` + its own `.borgata/local/index.db` |
| Whisper | A wake-up event · table `whispers` |
| Ledger | Append-only audit log · table `ledger` |
| The Wire | Notifier; a wire is a sent notification · table `wires` |
| Family state | Global key/value state · table `family` |
| The Books | Kanban web app |
| Morning Word | Daily briefing |
| Vetting | Deterministic verification steps a job must pass |
| Omertà | The mandatory secret-scan vetting step |
| Old jobs | Pattern retrieval over similar past work |
| The Bank | Whether Claude-crew work may run, from Claude Code's weekly-limit signal |
| Lay low | Global pause / kill switch |
| Tick | One bounded unit of Consigliere work between checkpoints |
| Crew floor | Minimum crew code requires for a hit |

---

## 21. References and inspiration

- **Paperclip** (MIT): orchestration for agent "companies" with org charts, tickets, heartbeats, budgets and approvals. Inspiration for the Books, atomic checkout and budgets. If code is copied, keep its licence notice in `THIRD_PARTY_NOTICES.md`.
- **Karpathy, "LLM Wiki"** (gist, April 2026): raw sources compiled into a persistent, linked markdown wiki with ingest/query/lint operations. Basis for the dossier (§7.4).
- **LangGraph** docs: persistence/checkpointers, tool-calling agents, `interrupt()` inside tools, `Command(resume=...)`.
- **Claude Code** docs: headless mode (`-p`), subagents, MCP configuration, permission settings. Check `claude --help` for the installed version's flags.
- **Ollama** docs: Modelfiles, environment variables, tool calling, Anthropic-compatible API.
