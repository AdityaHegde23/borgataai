# Night log — 2026-10-28

Every overnight hit appends an entry here: what changed, why, files, packages, tests and the eval line before and after. The runner's own log (start and end times, exit codes, commit counts) is in `../borgataai-turf/logs/overnight-2026-10-28/runner.log`, and the morning summary is `../borgataai-turf/logs/overnight-2026-10-28/MORNING.md`.

## J2 · jimmy-answer-ends-turn (J-007)

- **What:** the answer ends the Audience turn in code. `answer_audience` was already in `final_tools` (`src/borgata/audience/turn/shell.py`), so a successful answer routes to the existing `_wrap_up` and the model is no longer asked for a closing `end_tick` step (about 4 s on `qwen3.8:27b`). No core, shell, guard, tool or scheduled-tick change was needed: the wrap-up already writes `audience_turn_end`, and the template fallback is untouched.
- **D-054 still holds:** a second `answer_audience` raises `guards.Refusal` (a refused call is not `ok`, so it never ends the turn), and a model that never answers still drops to the template fallback (two `InvalidInput`s, one on each of two turns).
- **Files:**
   - `docs/jimmy/DECISIONS.md` — J-007. (The job ticket said "new J-005", but J-005/J-006 were already taken on 2026-10-29, so this entry is J-007.)
   - `tests/test_audience.py` — three scripted-fake-model tests: (1) one answer → one model call, turn closed, ledger as before with no `tool:end_tick`; (2) a `recall` then an answer → two model calls, same close; (3) two turns without a tool call → the template fallback, `SPOKEN_FALLBACK`.
- **Packages:** none.
- **Tests:** NOT run this session — the worktree's shell was gated, so pytest, ruff, pyright and even `py_compile` were all declined by the runner. This entry does not claim a pass; the three tests were validated by hand against the shell's `final_tools` → `after_tools` → `_wrap_up` path and the `Script` fake (`model.seen`), and the runner re-checks on every hit.
- **Eval:** n/a (no live-model step was involved).
