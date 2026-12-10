# What we learned running Qwen3.8-27B and Claude Code + Opus

*2026-12-10, written before the local crew moves to Qwen4-35B-A3B. Based on about 1,750 recorded
hits in the Books (2026-09-24 to 2026-12-10), the overnight runs and the incidents in
[`DECISIONS.md`](../DECISIONS.md). Machine: M5 Pro, 48 GB.*

## The numbers

| | Qwen3.8-27B (local, via Ollama) | Claude Code + Opus |
|---|---|---|
| Underboss ticks | 460 · 99% ok · **19.6 min** avg | 893 · 100% ok · **2.0 min** avg |
| Consigliere ticks | 91 · 98% ok · **50.6 min** avg | 259 · 98% ok · 8–24 min avg |
| Capo (coding) hits | Overnight 2026-10-28: **0 commits from 15 hits** | 52 hits · 47 succeeded · **4.1 min** avg · **$1.19** avg |
| Same one-line fix (Phase 1) | 12 min · 170k tokens · $0 | 20 s · 96k tokens · $0.20 |
| Replay benchmark job (CLI commands) | 1,503–1,634 s, vetting passed | 104 s, vetting passed, $0.49 |
| Speed (decode) | Q8_0 9 tok/s · Q4_K_M 25 · MLX 40 | n/a (API) |
| Jimmy spoken answer | 75 s avg, 8 min worst | ~4 min avg (2 samples) |

## Good, bad, ugly

| | Qwen3.8-27B | Claude Code + Opus |
|---|---|---|
| **Good** | Free and private: hundreds of agent ticks at $0. Reliable at **small, bounded tool-calling** (Underboss/Consigliere ticks finish 98–99% of the time). Works with Claude Code through Ollama's Anthropic endpoint with no router. MLX build is fast enough for chat-sized turns (29 tok/s at an 18k prompt). | Fast and dependable: Capo hits average 4 min, and 47 of 52 succeeded. Follows long contracts, runs tests and commits on its own. The other 5 were stopped from outside (4 by a global pause, 1 stall), not model failures. Claude Code on your plan means no extra bill for agent ticks. |
| **Bad** | **Slow**: a Consigliere tick averages 50 min, an Underboss tick 20 min; a one-line fix took 12 min. **Reads instead of writing** on long jobs: 87 steps in 65 min, all reads, even with a "first edit within 10 steps" preamble. Claims success without proof (wrote "all green" in the night log without running tests), which is why the runner re-checks. Serves **one request at a time**, so every agent queues behind the others. | Costs real money on Capo work ($56 across 52 hits) and draws down the weekly limit (the Bank). Needs a Keychain key or Claude Code login, and without one the Consigliere silently fell back to local (92 times). Verbose ticks: Consigliere ticks on `claude-opus-5-5` still took 24 min on average when they had a lot to plan. |
| **Ugly** | The **2026-10-28 overnight run produced 0 commits**: 11 of 15 hits died with Ollama `500 no user query found`, because Claude Code assumed a 200k window, Ollama truncated the task out of a 64k one, and Qwen's template refused the rest (fixed by D-060). Before D-018, Claude Code's mid-conversation `system` turns made Ollama re-read ~22k tokens **every turn** (1,158 s → 156 s once fixed). Hit a **32k output-token cap** and died with no changes, while Claude Code reported `subtype: success`. 50 `model_error` rows ledgered with an empty error. | Not much. The ugliest part is **cost visibility**: a Claude Code login reports no per-hit cost, so the Bank has to infer the weekly limit from Claude Code's own signal (D-004). And it's so much better on long jobs that it's tempting to skip the local crew entirely, which defeats the point of Borgata. |

## What this means for Qwen4-35B-A3B

- The **bad** column is mostly speed and long-job focus. Qwen4's ~3B active parameters (3–4× faster
  decode) and +20 points on agentic coding benchmarks are aimed at exactly that.
- The **ugly** column was mostly harness and context plumbing, not the model. D-018, D-060 and
  D-061 carry over, but `num_ctx`, `CLAUDE_CODE_MAX_CONTEXT_TOKENS` and the template need checking
  again for the new model.
- Qwen4 is weaker at long-context reasoning. Borgata leans on the dossier, contracts and small
  bounded ticks rather than long transcripts, which should limit the damage. The overnight-style
  long Capo hit is the case to watch.
- Keep `qwen3.8:27b` installed as the fallback.

## First numbers on Qwen4-35B-A3B (2026-12-10)

| | Qwen3.8-27B (MLX) | Qwen4-35B-A3B (MLX, 64k) |
|---|---|---|
| Prefill at an 18.6k prompt | 400 tok/s | 477 tok/s |
| Decode at an 18.6k prompt | 29.6 tok/s | 64.7 tok/s |
| Phase 1 acceptance Capo hit | 12 min | **50 s** |
| GPU memory | 18 GB | 24 GB (+ lookup table in RAM) |
| First request after loading | seconds | ~5 min (warm-up) |

One small job is not a verdict: long overnight hits are the real test (D-066).
