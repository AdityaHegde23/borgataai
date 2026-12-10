# Decisions made without Don

Don asked (2026-09-24) for all remaining phases to be built without check-ins, with every
decision taken on his behalf recorded here so he can review and patch later. Each entry: what,
why, and how to undo it. The spec (`docs/PROJECT.md`) is updated in the same change as always;
this file is the audit trail.

Format: `D-NNN · date · area` then **Decision / Why / Undo**.

---

### D-001 · 2026-09-24 · Ollama service settings
**Decision:** `~/Library/LaunchAgents/sh.brew.ollama.plist` now sets `OLLAMA_CONTEXT_LENGTH=65536`, `OLLAMA_KEEP_ALIVE=10m` (Don's choice), `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_MAX_LOADED_MODELS=2`, on top of the existing flash attention and q8_0 KV cache.
**Why:** the default 32k context made the delegated Qwen job run out of room (its prompt reached 32,665 tokens). Two slots: one for the single local Capo, one so the short Consigliere/Underboss requests run alongside it instead of evicting the Capo's prompt cache (Don: "have them wait in parallel and run in between"). 48 GB fits two 64k slots of `qwen3.8:27b`.
**Undo:** edit the plist, then `launchctl bootout gui/$(id -u)/sh.brew.ollama && launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/sh.brew.ollama.plist`. Note: `brew services` may rewrite the plist on upgrade; re-apply if so.

### D-002 · 2026-09-24 · Local concurrency: one Capo lane, one agent lane
**Decision:** at most **1** local-crew Capo hit at a time (spec said 2). Consigliere and Underboss agent ticks on the local crew use a separate lane of 1, so they interleave with a running Capo rather than queue behind it. Claude-crew limits unchanged (3 Capos, 2 Consigliere ticks).
**Why:** measured: one 27B model on one GPU; parallel Capos only slow each other down, and each needs its own 64k KV cache.
**Undo:** `[engine]` limits in `config/borgata.toml`.

### D-003 · 2026-09-24 · Crew routing by racket priority (Don's rule, encoded)
**Decision:** P1 rackets: Capo crew floor is `claude` (Opus). P2–P4: `local` by default; the engine may upgrade a hit to `claude` when the local Capo lane is busy and the Bank is open, and never when the Bank is closed. Critical jobs, `crew = claude` and trade floors still force Claude. Written into `config/underboss/priorities.md` (master data) and PROJECT.md §10.
**Why:** Don's instruction; keeps P1 quality high and uses local capacity for the rest.
**Undo:** `capo/crew_floor.py` and `priorities.md`.

### D-004 · 2026-09-24 · The Bank reads Claude Code's own limit signal
**Decision:** no spend accounting. Every Claude-crew hit runs with `--output-format stream-json`, whose `rate_limit_event` carries the plan's `seven_day` and `five_hour` utilization and `resetsAt`. The engine stores the latest reading (family `bank_usage`) and derives the Bank: **closed** when seven-day utilization ≥ 0.95, when a hit reports a limit rejection, or when Don closes it (`borgata bank close`); it reopens at `resetsAt` (or when Don opens it). P2–P4 hits may be **upgraded** to Claude only while seven-day utilization < 0.70, keeping the rest for P1. Per-job `--max-budget-usd` caps stay; hit costs are still recorded for visibility.
**Why:** Don's plan is Enterprise with a weekly limit shown in Claude Code; he asked not to build tracking. Claude Code already reports it on every run (verified 2026-09-24: `seven_day` 0.82, `five_hour` 0.16).
**Undo:** thresholds in `[engine]` (`bank_close_at`, `upgrade_ceiling`); logic in `underboss/engine/bank.py`.

### D-005 · 2026-09-24 · Parallel build with Opus agents; stacked PRs
**Decision:** independent modules (Books, vetting, dossier wiki, Wire/Lookout/P1, associates/old jobs) are built by parallel Opus agents on their own worktrees and branches; Claude (the lead session) builds the engine and Consigliere, reviews every branch, renumbers migrations on integration, and lands work as stacked phase PRs for Don to merge in order. Nothing is merged by an agent.
**Why:** Don allowed parallel agents; the core that carries guards, isolation and P1 stays with the lead.
**Undo:** n/a (process).

### D-006 · 2026-09-24 · Hits run in their own runner process; stream-json output
**Decision:** the engine never runs a hit in-process. It claims a queued hit atomically and spawns `python -m borgata.capo.runner <hit>`, which launches `claude -p` in its own process group and records the result. Output is `stream-json`, so the output file grows as the Capo works; stall = no output and no turf file change for 10 min. Kills go through a kill-request file plus SIGKILL to the process group, so the runner records why (stall → `timeout`; Don → `killed`; lay low / lost → `killed` and the job goes back to `ready` without counting an attempt). After a crash or reboot, the engine reconciles: a `running` hit whose runner is gone is marked lost and its job requeued.
**Why:** the engine can restart without killing hits, and state stays correct after a reboot (Phase 2 acceptance).
**Undo:** n/a (structural).

### D-007 · 2026-09-24 · Direct dispatch until the Consigliere exists
**Decision:** `[engine] direct_dispatch = true` makes the engine itself send `ready` jobs (and Don's `backlog` jobs, since nothing triages them yet) of blessed, active rackets to Capos at the floor crew (the §8.2.4 fallback policy). Phase 3 switches the default to waking the Consigliere, which then decides.
**Why:** lets Phase 2 be tested end to end before the Consigliere exists.
**Undo:** the flag.

### D-008 · 2026-09-24 · launchd plists are generated, not loaded
**Decision:** `borgata launchd render` writes plists for the Underboss engine, Lookout, Books and the daily Recruiter check into `launchd/`; `borgata launchd install` copies them to `~/Library/LaunchAgents` and loads them. Nothing is installed automatically.
**Why:** starting always-on daemons on Don's Mac is his call; everything is ready for one command.
**Undo:** `borgata launchd uninstall`.

### D-009 · 2026-09-25 · Vetting hardening (built by the vetting agent, reviewed)
**Decision:** Omertà scans every line *added* anywhere in base..HEAD (a key added then deleted still fails), via `gitleaks stdin` with a Borgata-owned config, `--ignore-gitleaks-allow` and an empty ignore path, so a Capo can't commit a `.gitleaks.toml`, `.gitleaksignore` or `gitleaks:allow` that switches a rule off. Findings never carry the secret. Everything fails closed: missing gitleaks, bad refs, an unknown trade, a crashing step, or HEAD moving during vetting all fail. Scope checks every path touched by any commit on the branch (not just the net diff); `.git/` and `.borgata/` are always out of scope; symlinks pointing outside the repo fail. Commit hygiene is strict (conventional subjects, no merges, branch on the racket's prefix; `feat!:` rejected). Every vetting subprocess gets its own env allowlist and git runs with hooks and fsmonitor off. Python/web trades raise sit-downs on any dependency-manifest, lock-file or migration change.
**Why:** a job is done when vetting passes, not when an agent says so (§2.5); vetting must hold against a Capo that is careless or adversarial.
**Undo:** `src/borgata/vetting/`, `[vetting]` settings.

### D-010 · 2026-09-25 · Dossier engine details (built by the dossier agent, reviewed)
**Decision:** Code owns page frontmatter (kind, summary ≤ 200 chars, sources required, updated). `[[links]]` must be slugs (no `../`, no absolute, no other namespace); links to pages not written yet are allowed and reported. The whole rendered page (frontmatter included) goes through Omertà; any finding refuses the write, and refusals are ledgered without the text. Search is BM25 over FTS5 with titles weighted 5×, all terms first then any term; index.md and log.md are read whole, not searched. docx is read with a small stdlib reader; pdf via `pypdf`; conversions cached in `<dossier>/.text/` (hidden, so never copied into a Capo's snapshot). Racket ids `underboss`, `family` and `books` are reserved.
**Why:** keeps the wiki small, linked and safe for local models while every guard stays in code.
**Undo:** `src/borgata/dossier/`, `[dossier]` settings.

### D-011 · 2026-09-25 · Claude-crew Consigliere authenticates with a Keychain API key, else runs local
**Decision:** a racket with `consigliere_crew = claude` uses `langchain-anthropic` with model `claude-opus-5-5` and the key in Keychain `borgata` / `anthropic_api_key`. If there is no key (Don's plan is Enterprise via Claude Code login, which the API can't use), the tick runs on the local crew and writes `consigliere_crew_fallback` to the ledger. Capo hits keep using Claude Code's own login. Answers §19's open question.
**Why:** no secrets in config; a missing key must degrade, not stop the racket.
**Undo:** `consigliere/agent.py`; set the Keychain key to enable the Claude crew for agents.

### D-012 · 2026-09-25 · Consigliere shell mechanics
**Decision:** (1) the tools node runs one tool call per graph step, so when LangGraph re-runs an interrupted node on resume, only that tool re-runs; (2) `send_capo`/`retry`/`call_sitdown` record what they started in family `consigliere_pending:<racket>` keyed by tool-call id, so a re-run picks it up instead of starting twice; (3) each process run is one tick with its own budget (tool calls, 400k tokens, 15 min), even when it resumes a paused thread; (4) two invalid model turns in a row, or a model error, switch the tick to the deterministic fallback, which uses the same guarded tools; (5) vetting runs in the tick runner before the resume value reaches the agent, and `open_pr` requires the latest vetting to have passed on the branch's current HEAD; (6) a job's Capo contract is the Consigliere's text inside the family contract template, with its allowed paths feeding the scope check; (7) every tool call is ledgered with free-text arguments reduced to their length; (8) Underboss orders reach a Consigliere through family `orders:<racket>`, read once at muster.
**Why:** guards in code, bounded ticks, and correct resumes across processes.
**Undo:** `src/borgata/consigliere/`.

### D-013 · 2026-09-25 · Engine runs Consigliere ticks; PRs are polled
**Decision:** `direct_dispatch` now defaults to false. The engine starts a Consigliere tick (its own process, `python -m borgata.consigliere.runner`, never imported by the engine) when a racket has news (job added, hit finished, sit-down answered, flags, raw docs, wiki edits, PR merged/rejected, orders) or every 2 h, one tick per racket at a time, within the agent lanes (local 1, Claude 2). Open PRs are polled through the racket's front every 10 min: merged → job `done` + kick-up; closed → job `ready` with the PR feedback in family `pr_feedback:<job>` and a wake. A lost tick is closed as `killed`; its checkpoint survives and the next tick resumes it. `borgata consigliere tick <racket> [--fallback]` runs one by hand. The CLI imports the Consigliere lazily so the engine process never loads LLM libraries (tested).
**Why:** Phase 3 wiring; keeps the engine LLM-free even at runtime.
**Undo:** `[engine] direct_dispatch = true` restores Phase 2 behaviour.

### D-014 · 2026-09-25 · The Books (built by the Books agent, reviewed and wired)
**Decision:** the Books only record decisions (rows + one ledger row + one whisper per action); the engine acts on the whispers (kill, lay low now, wakes). Every request must name a loopback host (blocks DNS rebinding) and every POST needs a same-origin Origin/Referer. Markdown renders with raw HTML off; only http(s) links render. Uploads refuse odd names, never overwrite (`-1`, `-2` suffixes), cap at 50 MB, and text uploads that fail Omertà are deleted and refused; wiki edits pass Omertà too. Blessing from the Books creates the onboarding job. Pause/resume only moves between `active` and `paused` (a racket in `sitdown` or `archived` can't be paused). Live refresh swaps only form-free fragments so typing isn't lost. Tests use `httpx2` (Starlette's current TestClient dependency). Not yet built: a log viewer, family-level sit-downs on the home page.
**Why:** a local, single-user board that still resists cross-site and rebinding attacks and never stores secrets.
**Undo:** `src/borgata/books/`.

### D-015 · 2026-09-25 · Escalation counts real failures, resumes sessions, and asks Don itself
**Decision:** a failure is a Capo hit that didn't succeed, or succeeded and failed vetting; hits killed by a reboot or lay low don't count. After `capo_retries_local` (default 2) local failures the crew floor becomes Claude (if `allow_escalation`, else the job is exhausted); after 2 Claude failures it is exhausted. On exhaustion the review step — code, not the agent — blocks the job, raises a sit-down with the vetting summary as context (urgency high if critical) and kicks up `blocked` + `sitdown_required`; the dispatcher refuses further hits. Don's answer restarts the count. A retry on the same crew continues the previous Claude Code session (`--resume <session>`, prompt = the feedback only); a retry that escalates to a new crew starts cold. Escalations are ledgered (`escalated`, `escalation_exhausted`).
**Why:** §10's rules must hold even when the model misjudges; resuming keeps the Capo's context (§8.3).
**Undo:** `src/borgata/capo/escalation.py`, `[limits] capo_retries_local`.

### D-016 · 2026-09-25 · P1 wording waits at most 30 s, then the template goes out
**Decision:** each tick the engine evaluates the P1 rules. A new alert (not already pending, not sent within the dedupe window) is stored as `p1_pending:<key>` and wakes the Underboss agent. The alert is sent as soon as the agent has worded it (`word_p1`), or after `p1_word_s` (default 30 s) with the rule's template — so a slow or dead model delays a P1 by at most that bound. P1s fire even while the family is lying low. Persistent conditions (a closed Bank, a blocked critical job) are checked against sent wires first, so they don't write a "suppressed" row every tick. `p1_word_s = 0` sends templates immediately.
**Why:** §8.6 — only the engine decides; the agent only words; a template always covers it.
**Undo:** `[engine] p1_word_s`.

### D-017 · 2026-09-25 · The Underboss agent
**Decision:** the Underboss agent runs on the shared guarded shell (`borgata/agentshell.py`, also used by the Consigliere), in its own process (`python -m borgata.underboss.agent.runner`), thread `underboss`, local crew by default (`[engine] underboss_crew`). The engine wakes it for P1 wording, the Morning Word (due from `morning_hour`, local time), alarming kick-ups (blocked, risk, sit-down required, or high urgency), Don's answers to family sit-downs, and every 4 h; it shares the local agent lane with Consigliere ticks. Its tools see only the Books' state (counts, flags, statuses — never job text, racket dossiers or sit-down details) and kick-ups; it acts through orders (family `orders:<racket>`, read once by that racket's Consigliere, which is woken by a whisper), wakes, pauses (never of a racket Don paused), boosts (≤ 24 h), family sit-downs (new table `family_sitdowns`, shown on the Books' home page), the Morning Word and P1 wording. With no model it publishes the templated Morning Word and nothing else. `[engine] underboss_agent = false` turns it off.
**Why:** §3.2, §8.8, §8.9.
**Undo:** `src/borgata/underboss/agent/`, `migrations/003_family_sitdowns.sql`.

### D-018 · 2026-09-25 · Local crew: stable prompt prefix, and only the allowed tools
**Decision:** the local crew's env adds two fixed Claude Code switches, `CLAUDE_CODE_MODEL_CAPABILITIES=-mid_conv_system` and `CLAUDE_CODE_TOTAL_TOKENS_REMINDER=off` (constants, never inherited). Every Capo launch adds `--tools <the built-in tools its allow list names>`; local hits also drop `Task`/`Agent` (a subagent's different prompt would evict the agent lane's cache). `TodoWrite` is gone from the defaults (not a tool in Claude Code 2.1.282).
**Why:** measured root cause of the slow local hits: Claude Code sends `role: "system"` turns mid-conversation, Ollama's `qwen3.8` renderer folds them into the top system block, so the prompt changed ~22k tokens in on every turn and llama.cpp (which can only resume a hybrid model from checkpoints near the end) re-read everything. With the fix the conversation is append-only: the calc job went from 1158 s / 10 full re-reads to 156 s / 1 (the cold first turn); `--tools` also cut the first prompt from ~24.6k to ~8k tokens. Both switches are internal to Claude Code: re-check after upgrades with `python3 bench/cache_probe/screen.py base` (should show `sys=[]`).
**Undo:** `crews/local_ollama.py` `PREFIX_STABLE_ENV`, `capo/dispatcher.py` `_builtin_tools`.

### D-019 · 2026-09-25 · Associates and old jobs (built by a parallel agent, reviewed and wired)
**Decision:** `config/associates.toml` holds MCP launch specs with env *names* only; secret values resolve from Keychain (`borgata` / `<associate>:<VAR>`) into the per-hit `mcp.json` (0600, outside the turf, deleted after the hit). A hit gets exactly the racket's enabled associates with `--strict-mcp-config`; an unknown associate, a missing secret, or an egress associate while `[associates] allow_egress = false` refuses the hit. Old jobs: per-racket index of the base branch's commits (no merges), BM25 computed from that racket's own statistics (so another racket's commits can't shift scores), hybrid `0.6 × lexical + 0.4 × cosine` with `nomic-embed-text` via Ollama (vectors as float32 BLOBs, brute-force cosine — not `sqlite-vec`), results under 0.2 dropped. The Consigliere re-indexes incrementally at every muster, has a `search_old_jobs` tool, and code adds the closest past changes to every fresh contract (§12's wording).
**Why:** §3.6, §12, §14; guards in code, isolation per racket, no new native dependency.
**Undo:** `src/borgata/associates/`, `src/borgata/old_jobs/`, `[associates]`, `[old_jobs]`.

### D-020 · 2026-09-25 · Replay benchmark design
**Decision:** `borgata bench run <cases.yaml> [--configs …]` replays each case under each configuration: `plain_local` / `plain_claude` (Claude Code headless with Borgata's launch flags, the job text as contract, no Consigliere), `borgata_local` / `borgata_claude` (the Consigliere drives: ticks, Capo hits in between, vetting, old jobs, escalation; `borgata_claude` sets the Capo floor to Claude), and `borgata_fallback` (the deterministic Consigliere). Every run gets a clone at the case's `before` commit with its `origin` removed, its own Borgata instance under `~/.borgata/bench/<run>/`, and the `bench` front that only records PRs — a replay can never push. Scores: outcome, vetting, convention match (Jaccard of files touched vs the real change), interventions (sit-downs), hits, escalations, wall time, tokens, Claude spend. Report: `bench/reports/<date>.md`. The Paperclip baseline is not run (not installed).
**Why:** §18; measuring whether the Consigliere, vetting and old jobs pay off against plain Claude Code.
**Undo:** `src/borgata/bench/`.

### D-021 · 2026-09-25 · Secrets caught in agent writing raise the Omertà P1
**Decision:** `borgata/omerta_watch.py` scans text the agents write — Capo contracts, job text, PR text, sit-downs, kick-ups, dossier pages and facts, Underboss orders, Morning Word, P1 wording. A finding refuses the write **and** writes a ledger `omerta_finding` (rule ids only, never the value), which the engine's P1 rules send as an immediate P1 (§8.6: "secret detected in a diff, contract, dossier or kick-up"). An unusable scanner refuses without a P1 (fail closed). Don's own Books uploads and wiki edits are refused on the page but raise no P1 (he's looking at the refusal already).
**Why:** before this, only secrets in a Capo's diff reached the P1 rule.
**Undo:** `src/borgata/omerta_watch.py`.
### D-022 · 2026-09-25 · Hybrid dossier search (built by a parallel agent, reviewed)
**Decision:** dossier pages are embedded with the local `nomic-embed-text` (shared `borgata/embeddings.py`, also used by old jobs) into `dossier_vectors` (migration 005, float32 BLOBs keyed by namespace, page, model and the page's content sha). Embedding is a catch-up step after each index update (missing or stale vectors only, batches of 32, never raises, after the write transaction commits), so failures retry at the next muster and unchanged pages are never re-embedded. Search with an embedder = 0.6 × normalised BM25 + 0.4 × cosine over the top-50 lexical ∪ top-50 semantic candidates of that namespace only, results under 0.2 dropped; any embedder failure falls back to plain BM25. The same `[old_jobs] semantic` switch controls it. Known limit: FTS5's BM25 uses table-wide statistics, so another namespace's pages can nudge scores (never results) — old jobs computes BM25 per racket; the dossier could follow later.
**Why:** §7.4 hybrid search; paraphrases ("signin" → the auth page) that BM25 alone misses.
**Undo:** `src/borgata/dossier/vectors.py`, `[old_jobs] semantic = false`.

### D-023 · 2026-09-26 · `borgata stop` / `borgata start` pause and resume the whole family
**Decision:** `borgata stop` sets family `stopped` (the Lookout treats a quiet engine as expected, the engine's tick does nothing), remembers the lay-low state and lies low, stops running Capo hits the lay-low way (job back to `ready`, no attempt counted), ends agent ticks (their LangGraph checkpoints survive), then shuts the engine, Lookout and Books down — via launchd if `borgata launchd install` was run, else via pid files in `data/run/`. Ollama is never touched. `borgata start` restores the previous lay-low state, clears `stopped` and starts the daemons; the engine's first tick reconciles anything left over. A Capo whose previous hit on the job was cut short by a pause (not a failure) continues that Claude Code session on the same turf (`--resume`, a "you were interrupted" prompt); the session id is taken from the stream's init event, so even a killed hit has one. `borgata status` shows the daemons and the family state.
**Why:** Don wants one command to free the laptop and one to resume where it left off.
**Undo:** `src/borgata/daemons.py`, `control.stand_down/stand_up`.

### D-024 · 2026-09-26 · Hit log viewer and "Ask the Underboss" (#55)
**Decision:** every hit has a page on the Books (`/hits/<id>`, linked from the hits list and the racket page): Capo hits show their stream-json output as a timeline (Capo text, tool calls with their key argument, tool results and errors truncated, the final result), agent ticks show their ledgered tool calls; running hits refresh every 3 s. Logs are read only from inside the hits folder and everything is HTML-escaped. The home page has an "Ask the Underboss" box: questions go into a new `questions` table (migration 006) and wake the Underboss agent, whose brief lists them and whose `answer_don` tool (Omertà-checked) answers from what it may see — kick-ups, the Books' state, its dossier. With no model, open questions are answered with the templated family status, marked as such.
**Why:** Don asked for #55; §3.2 "later: answers Don's 'what's going on?' questions".
**Undo:** `books/hitlog.py`, `routes/hits.py` hit page, `questions` table, `answer_don`.

### D-025 · 2026-09-28 · Per-racket commit identity
**Decision:** a racket may set `git.author_name` and `git.author_email` (manifest or settings, both or neither, validated: one line, no angle brackets, a real email shape). When set, Capo hits, vetting commands and Borgata's rebases get explicit `GIT_AUTHOR_*` / `GIT_COMMITTER_*` on top of their allowlisted env (never inherited); a half-set or malformed identity refuses the hit rather than commit under the wrong name. Without one, git's own config applies; if git has none either, a rebase commits as the branch's own author.
**Why:** client repos must see client-identity commits, not Don's personal email.
**Undo:** `src/borgata/gitident.py`.

### D-026 · 2026-09-28 · Work always starts from, and lands on, a fresh base
**Decision:** with an `origin`, the turf's base is fetched (`origin/<base>`, failures logged, never fatal) and new job branches start from it. Before a PR, the branch is rebased onto a fresh `origin/<base>` if it fell behind and vetting runs again on the new HEAD (the vetting-on-HEAD guard still holds); a conflict aborts the rebase, leaves the turf clean and refuses the PR with the conflicting files as feedback. Rackets without a remote are left alone.
**Why:** big client repos move fast; stale PRs waste review time.
**Undo:** `capo/turf.py` `fetch_base`/`rebase`, `actions._refresh_for_pr`.

### D-027 · 2026-09-28 · "Changes requested" reviews come back as work
**Decision:** a new PR state `changes_requested` — GitHub `reviewDecision: CHANGES_REQUESTED`, Azure DevOps reviewer vote −5 — sends the job back to `ready` with the review as feedback while keeping its PR; each review is acted on once. The next `open_pr` for a job with an open PR pushes the branch to that PR instead of opening another.
**Why:** most client feedback arrives as requested changes, not closed PRs.
**Undo:** `fronts/*.parse_pr_state`, the engine's `_poll_prs`.

### D-028 · 2026-09-28 · Tickets on jobs
**Decision:** jobs carry an optional `ticket` (e.g. `PROJ-123`, `#45`; restricted characters, migration 007). A ticketed job's branch is `<prefix><ticket-slug>-<job-id>` and its PR title is prefixed `[<ticket>] `. `borgata job add --ticket`, and the Consigliere's `create_job` takes one.
**Why:** client trackers link work by ticket.
**Undo:** `src/borgata/tickets.py`.

### D-029 · 2026-09-28 · Import tasks from the git host
**Decision:** fronts may implement `list_tasks(repo, label)` (GitHub: labelled open issues; Azure DevOps: work items). A racket with `import_issues: {label: …}` gets its open labelled tasks imported hourly by the engine (and on demand, `borgata job import <racket> [--label]`) as `don`-sourced jobs with the ticket and a link, each task once (tracked in family `imported_tasks:<racket>` and by ticket).
**Why:** Don plans client work in the client's tracker; Borgata should pick it up without copy-paste.
**Undo:** `src/borgata/importer.py`.

### D-030 · 2026-09-26 · Plain folders can be rackets (git set up at Don's request)
**Decision:** any folder can be added. If it isn't a git repository, the Add racket form offers "Initialise git here" (on by default, CLI `--init-git`): Borgata runs `git init` on `main`, adds a `.gitignore` for secrets and bulky folders (`.env*`, keys, `node_modules/`, `.venv/`, …) if there is none, and makes a first commit of what's there. That is the one write into a racket folder outside a Capo branch, and only when Don ticks it. Rackets with no remote get the new `local` front. The Books have a folder browser (directories under Don's home only). "Start now" (on by default) blesses the racket on enlist, creates the onboarding job and wakes its Consigliere; onboarding on a new or near-empty folder builds `context`/`questions` from `raw/` and asks Don what the project is for instead of inventing. Trades are guessed from `pyproject.toml` / `package.json`.
**Why:** Don: side projects are plain folders; adding a racket should lead straight into its setup.
**Undo:** `recruiter._init_repo`, the enlist options.

### D-031 · 2026-09-26 · The `local` front: Don reviews and merges in the Books
**Decision:** for rackets with no remote, `open_pr` records a local review (`local://<repo>?base=…#<branch>`) instead of pushing. The racket page's Review column links to a review page (commits, stat, diff) with **Merge into <base>** and **Send back** (feedback → job `ready`, Consigliere woken). Merge runs in Don's own checkout only if the base branch is checked out and the tracked files are clean, with `--no-ff`, aborting on conflicts — so Don's work is never touched. Agents still never merge; Don does, through the Books. The racket page also gets a setup checklist (dossier, documents, blessed, knowledge base, first task), "Open docs folder in Finder", and a task board (To do / In progress / Review / Needs you / Done).
**Why:** side projects with no git host still need review before code lands.
**Undo:** `fronts/local.py`, `books/review.py`.

### D-032 · 2026-09-28 · The Books redesign: app shell, sidebar, board per racket
**Decision:** the Books get a 2026 look without a build step: one hand-written design system (`static/books.css`, dark by default, light via the theme toggle, remembered in `localStorage`), Inter and JetBrains Mono, inline SVG icons (`_icons.html`), and a small vanilla `static/books.js` (tabs by URL hash, drag-and-drop upload, the folder browser, ⌘K jump-to palette, toasts, diff colouring). Every full page gets an app shell: a **left sidebar** listing every racket (priority dot and flags for running, waiting for review, sit-downs and paused, dim when unblessed or archived; refreshed on every ledger event), and a top bar with breadcrumbs, the jump-to box, the Bank meter and lay low. The racket page is tabbed: **Board** (kanban: To do / In progress / Review / Needs you / Done, with "+ New task" in a dialog), **Setup & dossier**, **Activity**, **Sit-downs** and **Settings**, where each flag has a plain-language explanation and the per-racket git identity ("Commit as") can be set. Actions redirect to their tab with a `?ok=` toast. HTMX + SSE stay; no JS framework, no npm.
**Why:** Don: "its 2026, the web looks like from 2010", and he needs to move between 3+ rackets fast and see at a glance which one needs him.
**Undo:** the templates and static files under `src/borgata/books/`.

### D-033 · 2026-10-01 · A paused racket is silent
**Decision:** when Don pauses a racket he hears nothing more about it until he resumes it. The P1 work rules (old sit-down, critical job, Bank closed with P1 work, deadline) skip paused rackets; Omertà findings, forbidden actions and database/disk alarms still fire, because those are about safety, not work. The Underboss agent's tools refuse paused rackets (except `resume_racket`, which still can't undo Don's pause); `roll_call` lists them as paused with no counts, kick-ups from them are left out of its brief and `read_kickups`, and the Morning Word names them once ("Paused: …"). The Books drop their sit-down, blocked and stale flags from the sidebar, Home and board; the racket's own page still shows its sit-downs so Don can answer them if he wants. Family sit-downs now record which racket they are about (`008_family_sitdown_racket`) and are hidden while it is paused. Running hits are not killed by a pause (lay low now does that).
**Why:** Don: "If I pause any project, I shouldn't see the questions about it… shut up about it."
**Undo:** `_P1_RACKET` in `p1.py`, `guards.racket(paused_ok=)`, the `quiet` branches in `books/queries.py`.

### D-034 · 2026-10-01 · Don is asked once
**Decision:** `call_sitdown` refuses a new sit-down while one is open for the same job (or a racket-wide one is open, for racket-wide questions), and while three are already waiting on the racket. The refusal quotes the open question and tells the agent to carry on or end the tick. The automatic "escalation exhausted" sit-down is skipped when the job already has an open one.
**Why:** onboarding the demo racket opened eight rewordings of the same question.
**Undo:** `consigliere/guards.no_repeat_sitdown`.

### D-035 · 2026-10-01 · Nothing is pushed until Don says so
**Decision:** every surveyed racket starts on the `local` front, even with an `origin` on GitHub or Azure DevOps: job branches stay on the laptop and Don reviews and merges in the Books. The detected host is shown as a note (`Draft.detected_front`). Settings → "Where work goes" switches a racket to its git host when it is worth pushing (only if it has an `origin` remote); from then on the Consigliere pushes job branches and opens PRs (still never merges). R&D rackets can stay local for good. `borgata enlist --front` still picks a host directly. Survey also refuses read-only folders (zip extracts often are) with how to fix it, and checks the id and path before running `git init`.
**Why:** Don: projects aren't pushed to origin until they're worthy, and some R&D never is.
**Undo:** the `front = "local"` default in `recruiter.survey`; the `front` flag in `books/actions.py`.

### D-036 · 2026-10-01 · The top bar explains itself; Home feels like an app
**Decision:** the Bank and the family state are each one pill that opens a short explanation with its action (one "Working ▾" menu holds Lay low and Lay low now, with what each does). Closing the Bank from the Books records `by: don`, so the engine never reopens it on its own. Home gets depth and motion: soft ambient glow, glass panels, an animated Underboss orb, the Morning Word and answers rendered as markdown and revealed word by word the first time they're seen, Ask the Underboss as a chat thread with typing dots and suggestion chips (sent with htmx, Enter to send), count-up stats and a live "family is working" dot. All motion respects `prefers-reduced-motion`.
**Why:** Don: two lay-low buttons were confusing, the Bank was unexplained, and Home "looks like an md file, not an AI application".
**Undo:** `_family.html`, `home.html`, `_questions.html` and the home section of `books.css` / `books.js`.

### D-037 · 2026-10-01 · A racket's knowledge lives in the racket (`.borgata/`), the family's in `~/.borgata/`
**Decision:** like Claude Code's `.claude/`, everything Borgata keeps about a racket lives in the racket's own folder:

```
<racket>/.borgata/
  racket.yaml, rules.md, context.md    optional config, yours to commit or not (unchanged)
  dossier/raw/, dossier/wiki/           documents and knowledge base: git-ignored by default
  local/index.db, local/checkpoints.db  machine state: facts, search index, vectors, old-jobs
                                        index; the Consigliere's memory. Never committed.
```

`.borgata/.gitignore` lists `dossier/`, `local/` and itself, so git (and a client) sees no change; deleting its `dossier/` line shares the knowledge base through git. One folder with parts, rather than two sibling dot-folders, so there is one thing to find, one path out of vetting scope (`.borgata/` already was), and the same "shared vs local" split `.claude/` uses. Code: each dossier's `index.db` is ATTACHed as schema `store` to the connection that uses it (`dossier/store.py`); the family DB no longer has the dossier or old-jobs tables (migration 009), so the existing SQL resolves there. A connection has at most one store attached; each store records its owner namespace and refuses any other, and switching stores inside a transaction is refused — isolation is now physical. The Capo snapshot copies only `wiki/` and `raw/`. The family's own state moves out of this repo to `~/.borgata/` (`data_dir`): the Books' DB, the Underboss's dossier and checkpoints, logs, `run/`, worktrees, and hit folders (they briefly hold Keychain-resolved associate secrets, which must never sit in a project folder). Existing data was moved by hand (no migration tool: there were only test rackets). Read-only folders are refused at survey (D-035).
**Why:** Don: "anything related or needed within a racket needs to be maintained in the racket folder… similar to how we have .claude", and racket material shouldn't sit in Borgata's own repo.
**Trade-off:** `git clean -x` in the racket deletes its dossier; backup stays open (#28).
**Undo:** `dossier/store.py`, `store.racket_dir`, migration 009, `data_dir` in `config/borgata.toml`.

### D-038 · 2026-10-02 · Delete tasks; sit-down history; onboarding runs by itself
**Decision:**
- **Delete a task at any step** (× on each board card, with a confirm). The job becomes `cancelled` and leaves the board; its running or queued hits are stopped (`kill_hit` whispers), its open sit-downs are closed, a tick waiting on one resumes with "Don deleted this task", and the Consigliere's tools refuse the job. A trigger (migration 010) makes `cancelled` final, so a late writer (a hit ending, a PR poll) can't revive it. The row stays for the ledger and hit history. An open PR on a git host is left for Don to close.
- **Sit-down history:** a sit-down on a job shows the earlier answered sit-downs on that job (question and Don's answer) as a thread above the new question, plus the task's title.
- **Onboarding is automatic.** The onboarding job is off the board; a banner shows "Learning this racket…" while it runs. Its brief says to build the wiki from what exists, write unknowns on a `questions` page, and ask Don only questions that truly need him, in one batched sit-down — never what the project is for or what to build first. In code, an onboarding sit-down never pauses the racket (`call_sitdown` forces `wait=false` for it): the Consigliere carries on, and Don's answer is delivered once in a later muster ("Don answered your questions"). Any Consigliere can now ask with `wait=false`.
**Why:** Don: see the previous conversation on the same task; delete a task from the board at any step; onboarding should be automatic, with a sit-down only if there are real questions.
**Undo:** `books/actions.delete_job`, migration 010, `queries.sitdown_history`, `call_sitdown(wait=)`, `muster.take_answers`.

### D-039 · 2026-10-02 · Dismiss a sit-down
**Decision:** every sit-down has **Dismiss** next to Answer. The sit-down becomes `cancelled`; a tick waiting on it resumes with "Don dismissed this question without answering: don't ask it again"; a non-blocking one is reported once at the next muster ("Don dismissed these questions… don't ask them again"). The task it was about stays as it is. Deleting a task still closes that task's sit-downs (D-038); dismissing is for questions Don doesn't want to answer, including ones on jobs he can't see on the board, like onboarding.
**Why:** Don deleted a task but a question (on the hidden onboarding job) stayed, with no way to remove it.
**Undo:** `books/actions.dismiss_sitdown`, `muster.take_dismissed`, the cancelled branch in `consigliere/runner._drive`.

### D-040 · 2026-10-02 · Task pop-up; one Consigliere tick per racket; drop obsolete jobs
**Decision:**
- **Bug fix:** the engine's liveness check matched the Capo runner module for every role, so a live Consigliere or Underboss tick looked "lost" one engine tick (10 s) after it started; the racket then looked free and a second tick of the same racket started beside the first. Each role now matches its own runner module. Defence in depth: a Consigliere tick takes an exclusive, non-blocking `flock` on `<racket>/.borgata/local/tick.lock` (released by the OS if the process dies); a second tick finds it held and ends at once ("another tick of this racket is running").
- **Task pop-up:** clicking a card opens the task: status, who added it, crew and tries; **why it needs you** (the reason the Consigliere gave when it stopped, from its `blocked` kick-up); the details; the questions on it (history and open ones, answerable and dismissable right there); **Happening now** (the running hit's live log); its runs and a timeline. It refreshes on ledger events but not while Don is typing. Actions: Delete; **Send back** a blocked or failed task with a note (job → ready; the note shows in the next muster).
- **After an answer** the card shows "answered · next up" (it is `ready` in To do until the Consigliere picks it up).
- **`drop_job`** (Consigliere): closes a job it created that is obsolete or replaced. Don's own jobs can't be dropped by an agent; for those it uses `mark_blocked` with the reason, which Don now sees on the task.
**Why:** Don, beta on a real racket: tasks couldn't be opened; Activity showed nothing while work happened; an answered task "went back to To do"; a "Needs you" task had no question and no reason.
**Undo:** `RUNNER_MODULES` in `engine/loop.py`, `consigliere/runner._racket_lock`, `books/templates/_job.html`, `queries.job_detail`, `actions.send_back_job`, `drop_job`.

### D-041 · 2026-10-02 · Time in stage; merge readiness shown up front; cache-busted assets
**Decision:** every card shows how long the task has been in its current stage ("in progress · 1h 5m"); `jobs.status_at` is kept by triggers (migration 011) so every writer is covered, and only the current stage is kept. The board also refreshes every minute so the times stay current. The local review page checks whether Merge can run (the base branch checked out, no uncommitted tracked changes) and, if not, says exactly why (with the files) and disables the button, instead of failing on click. Static CSS/JS URLs carry a version (`?v=`) so a browser never runs stale code after an update; cards also open the pop-up from their own `hx-on` handler.
**Why:** Don: Merge "does nothing" (his checkout had an uncommitted deletion); tasks still didn't open (his browser kept the old JS); wanted time-in-stage on each task.
**Undo:** migration 011's triggers, `review.blockers`, `asset_v` in `books/web.py`.

### D-042 · 2026-10-02 · Work branch, and Borgata may merge into it (never into main)
**Decision:** each racket can set a **work branch** (Settings): every task starts from it and its work is reviewed into it (created from the base branch the first time). A task can name its own **Merge into** branch, which wins. **"Wait for me to merge"** (on by default): off means Borgata merges a finished task into its target itself, once vetting has passed on the branch HEAD. The merge is code in `automerge.py`, not an agent choice, and happens in a throwaway worktree so Don's checkout is never touched. It refuses (and the task waits in Review) when: the switch is on; the target is the base branch, `main` or `master`; the task is critical; the racket's work goes to a git host (merge the PR there); the target is checked out somewhere; or the merge conflicts. A form posted without the switch changes nothing (an unchecked box isn't sent, so a missing field must not mean "auto-merge on"). The CLAUDE.md hard rule now reads accordingly.
**Why:** Don wants all work collected on a branch of his choice and merged without asking, so nothing ever lands on main by itself, while tasks aimed at a specific branch go there.
**Undo:** `branches.why_wait` returning a reason always; `automerge.try_merge` call in `consigliere/tools/actions.open_pr`.

### D-043 · 2026-10-02 · Task chains: serial numbers, dependencies, independent tasks in parallel
**Decision:**
- **Serial numbers:** every task is `#1, #2, …` within its racket (`jobs.seq`, set by a trigger, migration 013). Cards, the pop-up and the Consigliere's muster use them, and tools accept `#3` wherever a job id goes.
- **Chains:** `job_deps` says which tasks must finish (done or cancelled) before a task may start; a task the Consigliere split (`parent_id`) is an umbrella that never runs itself and is closed by the engine once its children are finished. All within one racket (refused across rackets), and loops are refused. Don sets dependencies in New task ("Depends on") or in the pop-up ("Waits on … Add"); the Consigliere with `create_job(depends_on=…)` and `link_jobs`. The board shows "waits on #3" on a task that can't start yet and the pop-up shows the whole chain (part of, waits on, split into, then unlocks).
- **Independent tasks run side by side:** `send_capo` no longer pauses the Consigliere's tick. It refuses a task whose chain isn't clear (code, `guards.may_start`) or that already has a Capo, and otherwise starts it and returns. Muster lists "Ready to start now: #2, #5" and tells the agent to start every one; the deterministic fallback does the same. Claude-crew tasks start at once (up to `claude_capo_lanes`); local-crew tasks queue for the local lane (the board shows "queued · local crew"). Finished Capo hits are reviewed in code at the next muster (vetting, escalation, learnings, once each) and their outcome is in the brief; ticks that paused on a Capo before this change still resume the old way.
- `borgata start` applies pending migrations itself, and `borgata stop` works with migrations pending.
- A racket with a task that may start and no Capo queued or running gets a Consigliere tick at most every `idle_work_tick_min` (30) minutes, so ready work never just sits until the next scheduled tick.
**Why:** Don: tasks need serial numbers and parent/child chains; independent tasks should move to in progress, queueing for the local crew and just starting on Claude.
**Undo:** `db/chains.py`, `guards.may_start`, the non-blocking `_dispatch` and `muster.review_finished`, migration 013.

### D-044 · 2026-10-02 · Capos get what development needs; results reach a running tick
**Decision:** the family Capo policy (`config/capo/tools.toml`) now allows everyday development inside the Capo's own worktree: installing dependencies (npm/pnpm/yarn/pip/uv), node/npx/python and the usual build and test tools, file operations (mkdir, cp, mv, chmod, rm), and file-level git (`restore`, `stash`, `apply`, …). Still denied: `git push`, remotes, `git config`, other worktrees, switching branches (`checkout`/`switch`; use `git restore`), destructive cleans, network tools (curl, wget, ssh, rsync, nc), `sudo`, deleting outside the tree, publishing packages, `gh`/`az`, WebFetch/WebSearch. Vetting still checks every diff. The P1 "forbidden action" rule now counts only denials that match the deny list (`forbidden_denials` on the hit), not commands that were merely missing from the allow list. A Capo that finishes during a long Consigliere tick is reviewed after the tick's next tool call and its outcome appended to that result ("Meanwhile: Capo results"), so a task doesn't sit in `vetting` until the following tick.
**Why:** Don: Capos hit permission denials (chmod, git restore/stash, npm install) and one of those set off a P1; task #8 sat "vetting" for 8 minutes while the tick that sent it kept running.
**Undo:** `config/capo/tools.toml`; `ShellSpec.news`; `_forbidden_count` in `capo/dispatcher.py`.

### D-045 · 2026-10-02 · Merges ignore unrelated uncommitted work; questions read as text
**Decision:** a local review's Merge no longer requires a spotless checkout. Borgata first computes the merge with `git merge-tree --write-tree` (nothing in Don's checkout is touched) and refuses only if it would conflict, or if it would change a file Don has uncommitted (or untracked) work in, naming those files. Otherwise `git merge --no-ff` runs in his checkout and his other uncommitted work stays as it is. The base branch must still be checked out. Sit-down questions, their context and agent notes are rendered as markdown (raw HTML escaped), and an inline enumeration ("… (1) … (2) …") becomes a numbered list; the Consigliere is told to write questions that way.
**Why:** Don had moved `project.md.rtf` into the dossier, leaving its deletion uncommitted, and every review was refused because of it. Sit-down text showed as one bold paragraph.
**Undo:** `books/review.blockers`; the `agent` template filter.

### D-046 · 2026-10-02 · The orb is Borgata's logo
**Decision:** the animated gradient orb (purple → pink → blue → green ring around a dark glass core, turning slowly) becomes Borgata's logo: the live CSS orb in the sidebar brand, and `static/logo.svg` (a static rendering with a slow SVG spin) as the browser-tab and touch icon.
**Why:** Don liked it and asked for it as the official logo.
**Undo:** `_sidebar.html` brand, the icon links in `base.html`.

### D-047 · 2026-10-02 · One local context size; honest crew labels; help; local time
**Decision:**
- **Bug fix (local slowness):** the Consigliere asked Ollama for a 32k context, the Underboss for 16k, and Capos used Ollama's 64k default. Context size is a load parameter, so Ollama kept reloading the 18 GB model (and could hold two copies) whenever callers alternated. Every caller now uses `crews.local.num_ctx` (65536, equal to `OLLAMA_CONTEXT_LENGTH`). Thinking is configurable per agent: on for the Consigliere (planning, contracts), off for the Underboss (summaries; measured about 2x faster per step).
- **Honest labels:** a Consigliere set to the Claude crew needs an Anthropic API key in the Keychain; without one it runs locally. The hit row now says so (crew local, the local model), and Settings shows a warning with the command to add the key.
- **Help:** a "?" in the top bar opens "How Borgata works": who's who, a task's life, what needs Don, the controls.
- **Local time:** every time shown is in the machine's local time zone (Don's laptop), and "today" is his local day. Storage stays ISO-8601 UTC.
**Why:** Don: local felt drastically slower than it should; asked for a help popup and local times.
**Undo:** `LocalCrewSettings.num_ctx`/`*_think`, `keys.py`, `_help.html`, `fmt_ts`.

### D-048 · 2026-10-02 · Vetted work opens its review in code; 12-hour clock; golden orb
**Decision:** when a finished Capo hit passes vetting, the review (local) or PR (git host) is opened right away in code, with the task title and the Capo's summary, instead of waiting for the Consigliere's next `open_pr` (a long or interrupted tick could leave a vetted task sitting in "vetting"); auto-merge (D-042) follows from there. Times show on a 12-hour clock in local time. The logo's ring is gold.
**Why:** Don: #8 had passed vetting and then sat with nothing happening; prefers a 12-hour clock and a golden ring.
**Undo:** `muster._open_review`; `fmt_ts`; the orb gradient in `books.css` and `logo.svg`.

### D-049 · 2026-10-02 · Agents on Claude Code; Family settings; per-project Claude access
**Decision:**
- **Agents on Claude Code (default for the Claude crew):** a Consigliere or Underboss tick on the Claude crew runs as one `claude -p` session on Don's plan. It gets exactly Borgata's prompt (`--system-prompt`, replacing Claude Code's own), no built-in tools (`--tools ""`), and only Borgata's tools through `borgata.agent_mcp`, a small stdio MCP server that builds the same `ShellSpec` as the LangGraph shell and handles each call the same way (arguments validated, guards in the tool code, refusals as text, every call ledgered, the step budget, Capo news). The environment is the Claude crew's allowlist; never `--dangerously-skip-permissions`. Nothing can pause inside a session, so sit-downs are asked without waiting and answers arrive at a later muster. If Claude Code fails or times out, the deterministic fallback runs. The muster still runs in code first. Measured: a full Consigliere tick in 24 s on Claude Code against 25+ minutes on the local crew.
- **Routing** (`agent_route.py`): local crew → local; Claude crew → Claude Code, or the API when the racket (or the family) chose "API key" and a key is saved (else Claude Code); a closed Bank → local; no `claude` command → local. Hit rows record what really ran.
- **Family settings page** (sidebar → Settings): the Underboss's crew, the Consigliere crew for new projects, and how agents reach Claude (Claude Code or API key). **Per project**: "How the Consigliere reaches Claude" (family default, Claude Code, API key) with the project's own optional key, and a line saying what it runs on right now. Keys are stored only in the macOS Keychain (`borgata` service), shown masked (`••••abcd`), and can be replaced or removed.
**Why:** Don: everything should be Claude Code, with a project-level choice of Claude Code or an API key; asked for dashboard-level settings. One racket's Consigliere had been running locally (no API key) and stalling the whole board.
**Undo:** `agent_route.for_consigliere` / `for_underboss` returning local or API only; `agentcode.py`, `agent_mcp.py`, `routes/settings.py`.

### D-050 · 2026-10-02 · Merging is an explicit choice, needs a work branch, and applies to waiting reviews
**Decision:** the "Wait for me to merge" switch is replaced by an explicit choice, "Merging finished work: Wait for me to review and merge / Merge automatically into the work branch". Automatic merging requires a work branch, which can't be the base branch, `main` or `master` (refused with a message). When Don switches to automatic (or changes the work branch), tasks already waiting in Review that target the base branch are re-targeted to the work branch and merged there by `automerge.try_merge`, with all its refusals; tasks with their own target are left alone. When Borgata leaves a task for Don, it records why, and the review page says so.
**Why:** Don turned the switch on expecting Borgata to merge, but on meant "wait"; and with no work branch set, everything targeted main, which Borgata never merges by itself.
**Undo:** the `merging` field in `routes/racket.py`; `actions.apply_auto_merge`.

### D-051 to D-058 · 2026-10-25 · Jimmy (the Audience)
Moved to [`docs/jimmy/DECISIONS.md`](jimmy/DECISIONS.md), with Jimmy's later decisions (J-001 onward).

### D-059 · 2026-10-28 · Two Ollama slots, sized to memory (superseded by D-060)
**Decision:** Ollama runs `NUM_PARALLEL 2` with a 64k context and a `q8_0` KV cache (flash attention on), replacing §6.2's `NUM_PARALLEL 4` and `KEEP_ALIVE -1`; keep-alive is `10m` (Don's rule) and `OLLAMA_CONTEXT_LENGTH` is set to match `[crews.local] num_ctx`. The engine's local lanes (`local_capo_lanes + local_agent_lanes`) must not exceed `NUM_PARALLEL`. Claude Code dev sessions on Qwen (`scripts/claude-qwen.sh`) may run two subagents at once.
**Why:** on 48 GB the GPU gets ~36 GB. Weights are ~17 GB and each 64k slot is ~16 GB at f16, ~8 GB at q8_0, so four slots never fit and two fit only with q8_0. More slots would spill to CPU and slow every hit. Estimate, to confirm with `ollama ps` (§19).
**Undo:** `launchctl setenv OLLAMA_NUM_PARALLEL 1`, `local_agent_lanes = 0`.

### D-060 · 2026-10-29 · Tell Claude Code the real window; Q8_0 at 128k, one slot
**Decision:** every local Claude Code hit (the `local` crew, `scripts/qwen-capo.sh`, `scripts/claude-qwen.sh`) sets `CLAUDE_CODE_MAX_CONTEXT_TOKENS` to `num_ctx`, and the scripts also set the prefix-stable switches the crew already used (#35). `num_ctx` and `OLLAMA_CONTEXT_LENGTH` go to 131072. The local model is `qwen3.8:27b` at Q8_0 (the old Q4_K_M stays as `qwen3.8:27b-q4_K_M`). Ollama runs one slot and one loaded model.
**Why:** the 2026-10-28 overnight run got 0 commits. 11 of 15 hits died with Ollama 500 "no user query found in messages" after 21–52 steps, every one at 45–64k input tokens: Claude Code assumed a 200k window and never compacted, Ollama dropped the oldest turns (the task) to fit 64k, and Qwen's template refuses a conversation with no user query. The rest timed out: `qwen-capo.sh` lacked the prefix-stable switches, so each step re-read the whole prompt (1–2 min). D-059's two slots were wrong too: Ollama logs "model architecture does not currently support parallel requests" for qwen35, and the model's cache is far smaller than D-059 estimated (Q8_0 at 128k: 32 GB, 100% GPU).
**Undo:** remove the variable from `crews/local_ollama.py` and the scripts; `num_ctx` back to 65536.

### D-061 · 2026-10-29 · The local model is the MLX build of qwen3.8:27b
**Decision:** `qwen3.8:27b` points at Ollama's MLX build (`qwen3.8:27b-mlx`, nvfp4, 18 GB); `-q4_K_M` and `-q8_0` stay installed. Overnight hits get 90 minutes (J0 120) and a fixed preamble: read only what the task names, first edit within 10 steps, commit each working piece.
**Why:** with D-060's fix the rerun had no errors, but Q8_0 generated at 7–9 tok/s: J0 spent 90 minutes and J1 48 minutes reading files with no commit, and one compaction took 28 minutes (11.9k tokens). Measured on the M5 Pro, 48 GB, same prompt, thinking off: Q8_0 9.4 tok/s; Q4_K_M 25.2; MLX 40. At an 18.6k-token prompt: Q4_K_M 282 tok/s prefill and 17.5 generation, MLX 400 and 29.6. Claude Code on the MLX build calls tools and reuses Ollama's prompt cache (second call 3.2 s, 29k tokens cached). `-mtp-q4_K_M` is the same build as `-q4_K_M` (same ID).
**Undo:** `ollama cp qwen3.8:27b-q4_K_M qwen3.8:27b` (or `-q8_0`); restore the limits and drop `FOCUS` in `scripts/overnight.sh`.

### D-062 · 2026-10-29 · Overnight hits run on Qwen Code
**Decision:** `scripts/qwen-capo.sh` takes `QWEN_CAPO_HARNESS=qwen` to run a hit on Qwen Code (`@qwen-code/qwen-code`, pinned 0.26.4) instead of Claude Code, and `scripts/overnight.sh` uses it. Same worktree, branch, `env -i` allowlist and Ollama model; Qwen Code talks to Ollama's OpenAI endpoint. Its settings are `config/qwen-code/settings.json`, loaded as system settings so a turf's `.qwen/` can't loosen them: the real 128k window, 30-minute request timeouts, no telemetry or auto-update, and deny rules for push, merge, rebase, reset, `gh`, `security`, `~/.ssh` and `.envrc`. Approval mode is `auto-edit` with an allowlist; never `yolo`. The runner now checks every hit itself (pytest, ruff) and keeps uncommitted work as a patch. Borgata's own crews stay on Claude Code.
**Why:** on the MLX build (D-061), Claude Code hits still only read: J0 made 87 steps in 65 minutes and J1 34 steps in 48 minutes, all reads, and the focus preamble didn't change that. On the same J1, Qwen Code wrote its first file after 21 minutes. It couldn't test or commit because the harness passed shell rules as `Bash(...)`: headless Qwen Code then never registers its shell tool, even though those rules approve calls. It also wrote "all green" in the night log without running anything, which is why the runner verifies. With `run_shell_command(<prefix>)` rules a smoke test ran the test command and `git status`, was refused `pip install`, and reported that honestly.
**Undo:** drop `QWEN_CAPO_HARNESS=qwen` from `scripts/overnight.sh`; `npm rm -g @qwen-code/qwen-code`.

### D-063 · 2026-10-30 · Qwen Code shell rules cover compound commands
**Decision:** `scripts/qwen-capo.sh` also allows `cd`, `tail`, `head`, `grep`, `wc`, `echo`, `git log` and `git show`, and the overnight focus preamble tells hits to run plain commands from the worktree (no `git -C`, `.venv/bin`, `$(...)` or heredocs). `scripts/overnight.sh --lanes "slug:J1,J2 ..."` restarts a night mid-way without J0.
**Why:** the first Qwen Code night (J0–J2, five hours) made no commits. Qwen Code checks every part of `cd <turf> && uv run pytest ... | tail -40` against the allow rules, so the hits' test runs were all declined, and without tests they never committed. A smoke hit with the same command shapes then ran pytest and committed with no denials.
**Undo:** drop the helper rules; hits lose their test runs again.

### D-064 · 2026-11-26 · A failed P1 wire backs off
**Decision:** the engine retries a P1 whose last wire failed after `wire.retry_minutes` (5), then 10, 20, … minutes, capped at `wire.dedupe_hours`. Failures count from the key's last successful send. Retries never stop; a later success resets the wait.
**Why:** with no working channel, `_p1` re-queued the alert on every loop because only a *sent* wire counted. The family DB held 8,642 failed wires (7,466 for one sit-down), and each retry woke the Underboss agent to word it again (#103).
**Undo:** drop `_backing_off` from `Engine._p1`.

### D-065 · 2026-11-26 · A woken Consigliere goes before a routine Underboss tick
**Decision:** `_wake_underboss` gives up the lane when a woken Consigliere on the same crew isn't ticking yet, unless the Underboss has a P1 to word. Audience turns still go first. The deferred reasons hold, so the Underboss ticks on the next free loop.
**Why:** with one local agent lane, a job Don added waited behind a routine Underboss tick and an Audience turn, about 2.5 minutes before its Consigliere even started (#104).
**Undo:** drop the `_consigliere_waiting` check from `_wake_underboss`.

### D-066 · 2026-12-10 · The local crew runs Qwen4-35B-A3B at a 64k window
**Decision:** the local model is `qwen4:35b-a3b-nvfp4` (Qwen4-35B-A3B, Ollama's MLX build, ~36 GB) on Ollama 0.40.21. `num_ctx`, `OLLAMA_CONTEXT_LENGTH`, `CLAUDE_CODE_MAX_CONTEXT_TOKENS` (through `num_ctx`), the scripts' `QWEN_CAPO_CTX` and Qwen Code's `contextWindowSize` all go from 131072 to 65536. `qwen3.8:27b` stays installed as the fallback. The tag is pinned explicitly rather than aliased, so `ollama list` shows what actually runs.
**Why:** Don's call (#109). Qwen4 scores 10–20 points higher on agentic-coding benchmarks and decodes 3–4× faster (about 3B active parameters), which targets the local crew's worst problems: slow ticks and long jobs that only read (`docs/research/model-usage-insights.md`). Its long-context reasoning is weaker; Borgata keeps prompts small through the dossier, contracts and bounded ticks. The window is 64k because Ollama gives the GPU 37.4 GiB on this 48 GB Mac: ~36 GB of weights plus a 128k KV cache doesn't fit, and a model split between CPU and GPU would be slow. D-060 still holds: Claude Code is told the real window, so it compacts instead of losing the task.
**Measured** (M5 Pro, 48 GB, thinking off): Ollama loads it 100% on GPU as 24 GB, with the ~20B n-gram table in host RAM ("host-backed Qwen PLE"). The first request after a load takes ~5 min while that table pages in; keep-alive (10m) hides it afterwards. At D-061's 18.6k-token prompt: prefill 477 tok/s (qwen3.8 MLX: 400), decode 64.7 tok/s (29.6). The Phase 1 acceptance hit (`tests/test_live_capo.py`, local crew) passed in 50 s with one commit and a structured result; on qwen3.8 it took 12 min. Long, many-turn hits are still unmeasured: watch the next overnight run.
**Undo:** set `model = "qwen3.8:27b"` and `num_ctx = 131072` in `config/borgata.toml` and `config.py`, the scripts' defaults and Qwen Code's `contextWindowSize`; set `OLLAMA_CONTEXT_LENGTH=131072` in `~/Library/LaunchAgents/sh.brew.ollama.plist`, then `launchctl kickstart -k gui/$(id -u)/sh.brew.ollama`.
