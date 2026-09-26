# Borgata

A local multi-agent system that takes over day-to-day building work across your projects
("rackets"): a deterministic **Underboss** engine with an agent, one **Consigliere** agent per
racket, and **Capos** (headless Claude Code) doing the coding on a local model (Qwen via
Ollama) or on Claude. Agents open PRs; you approve. The full design is
[`docs/PROJECT.md`](docs/PROJECT.md); every decision taken without you is in
[`docs/DECISIONS.md`](docs/DECISIONS.md).

## First run

```bash
export UV_SYSTEM_CERTS=1            # this machine's TLS interception (see .claude/memory)
uv sync
uv run borgata db migrate
uv run borgata books serve          # the Books on http://127.0.0.1:8765
```

On the Books' home page paste a repo path to enlist a racket (or `uv run borgata enlist
<path>`), set its flags, drop business documents into its dossier, and bless it. Blessing
creates the onboarding job: the Consigliere learns the racket and builds its wiki.

Then start the family, and stop it whenever you need the laptop:

```bash
uv run borgata start                # engine, Lookout and Books in the background
uv run borgata status
uv run borgata stop                 # pause everything; `start` resumes where it left off
```

`stop` puts running jobs back in the queue (no attempt counted) and `start` lets each Capo
continue its interrupted Claude Code session. Ollama is left alone (it unloads itself after
10 minutes).

## Before real use

- **Phone alerts (P1 only):** set `[wire] imessage_to` in `config/borgata.toml`, optionally
  `keyring set borgata ntfy_topic`, then `uv run borgata wire test`.
- **Git hosts:** `gh auth login` (or `keyring set borgata github_token`) for GitHub; the Azure
  CLI with the devops extension for Azure DevOps. Keep branch protection on base branches:
  agents only push `agent/*` branches and open PRs.
- **Claude-crew agents (optional):** `keyring set borgata anthropic_api_key`; without it the
  Consigliere and Underboss agents run on the local model (Capos use Claude Code's login).
- **Always on:** `uv run borgata launchd install` loads the engine, Lookout, Books and the daily
  Recruiter check as launchd agents (`borgata launchd uninstall` removes them).

## Everyday commands

See `CLAUDE.md` → Commands. Highlights: `roll-call`, `job add|list`, `send capo`, `bless`,
`pause|resume`, `lay-low [--now|--off]`, `bank status|open|close`, `consigliere tick`,
`underboss tick`, `bench run`.

## Development

`uv run pytest` · `uv run ruff check . && uv run ruff format --check .` · `uv run pyright`
