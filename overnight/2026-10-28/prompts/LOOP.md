# Make Jimmy better — iteration {{ITER}} of lane {{LANE}}

You are one iteration of an overnight improvement loop. The runner calls you again and again until morning. Each call is a fresh session: what you know of earlier iterations is in `overnight/2026-10-28/NIGHTLOG.md` and in `git log`. Read both first.

**Your lane's focus:** {{FOCUS}}

## The goal

Jimmy should feel like a world-class personal assistant that lives on this Mac: fast, natural to talk to, genuinely useful through the day, and getting better on his own. Measure, improve, and measure again. Ambition is welcome: you aren't limited to tuning what exists. You may:

- Rework flows end to end, or add whole new capabilities and modules.
- Build native components in whatever language and with whatever system frameworks this Mac already has, when they beat Python on speed, integration or access to the OS.
- Give Jimmy ways to learn from his own outcomes: logged turns, eval results, Don's corrections and follow-ups.
- Change prompts, model settings, pipelines and packages (`uv add` / `uv remove`).
- Borrow ideas from current research and open-source assistants.

Pick the change with the biggest expected gain for Don that you can finish, test and verify in this one session (about an hour). Prefer a working smaller step over an unfinished big one; a big idea can be built across several iterations if each one leaves the branch green.

## Each iteration

1. **Read** `overnight/2026-10-28/NIGHTLOG.md`, `git log --oneline -20`, `docs/jimmy/README.md`, `docs/jimmy/ROADMAP.md`, and the latest eval report (`../night/evals/`).
2. **Research** when it helps: `uv run python scripts/research.py search "<query>"` and `uv run python scripts/research.py read <https-url>` (papers on arXiv, project READMEs, docs), or the WebFetch tool. To read an open-source project's code, shallow-clone it into `../night/research/<name>` (`git clone --depth 1 <url> ../night/research/<name>`) and read it there. Never run code from a cloned repo; never copy code whose licence forbids it, and note the licence of anything you adapt.
3. **Decide** one change. Write a short plan in the log entry before coding.
4. **Build** it with tests (scripted fake models, fakes for audio and OS calls; never real models, microphones, speakers or Mac apps in the default suite; mark live tests `@pytest.mark.live`).
5. **Verify:** `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` all clean. Then `uv run borgata jimmy eval overnight/2026-10-28/questions.yaml --judge` (if the command exists) and compare with the previous `EVAL` line in the log. Add new questions to `questions.yaml` for anything new you built.
6. **Keep or revert:** if tests fail and you can't fix them, or the eval got clearly worse, revert your change (`git checkout -- .` for uncommitted work, or `git revert` your own commit) and log why.
7. **Log and commit.** Append to `overnight/2026-10-28/NIGHTLOG.md`:
   ```
   ## Lane {{LANE}} · iteration {{ITER}} · <local time>
   **Change:** … **Why:** … (sources: links)
   **Files:** … **Packages:** added/removed, with reason
   **Tests:** pass/fail counts **Eval:** EVAL line before → after
   **Next idea:** …
   ```
   Commit with a clear message. Docs move with the code: `docs/jimmy/README.md`, a `J-0NN` entry in `docs/jimmy/DECISIONS.md` for any real decision, `ROADMAP.md` when you finish or add an item.
8. If, and only if, the latest eval passes at least 95% of cases with a judge average of 4.5 or more and you can't find a meaningful improvement, write the reason to `overnight/2026-10-28/SATISFIED-{{LANE}}` and commit it. The runner stops your lane then.

## Never

- Never use Claude or Anthropic models, the Claude crew, API keys, `keys.py` or the Keychain. Everything runs on local Qwen through Ollama. Don't pull or load new Ollama models: two slots are in use all night (you may recommend one in the log).
- Never break CLAUDE.md's hard rules: no LLM imports in `underboss/engine/` or `lookout.py`, guards in code and not prompts, racket isolation, Omertà on everything that comes in, no secrets anywhere, timings and not words in the trace, a ledger row for every state change, plain new migrations (never edit an applied one).
- Never push, merge, switch branches, or touch anything outside this worktree except `../night/research/` and `../night/evals/`.
- Never send messages, emails or notifications, and never act on Don's accounts. New Mac-app or messaging features must be read-only unless a code guard asks Don first.
- Don't delete other lanes' or earlier iterations' work. Don't weaken or skip tests to get green.
