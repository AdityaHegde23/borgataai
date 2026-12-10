# Qwen4-35B-A3B vs Qwen3.8-27B for Borgata's local crew

*Research note, 2026-12-10. Status: **switched** (D-066) to `qwen4:35b-a3b-nvfp4` at a 64k window; `qwen3.8:27b` stays installed as the fallback. What we learned on the old model: [model-usage-insights.md](model-usage-insights.md).*

Borgata's local crew runs Claude Code headless against Ollama for long, tool-heavy coding hits on
one Apple Silicon Mac. Qwen4-35B-A3B came out on 2026-12-04. This note collects what is known
about it and sets out how to test it before switching.

> **Source quality.** Hugging Face returned 503 while this was written, so Qwen's model cards and
> the HF release blog were read only through secondary pages that quote them. Independent numbers
> come from Artificial Analysis (AA). Every number below is labelled; empty cells were left empty
> on purpose.

## 1. The model

| | Qwen3.8-27B | Qwen4-35B-A3B |
|---|---|---|
| Released | Aug 2026 | 2026-12-04 |
| License | Apache 2.0 | Apache 2.0 |
| Type | Dense | Mixture of experts (MoE) |
| Parameters | 27B | 35B total, ~3B active per token (the HF blog says ~3.8B active, plus a ~20.5B n-gram embedding table and a ~2B MTP drafter) |
| Layers | 64: (3 × Gated DeltaNet + 1 × Gated Attention) repeated | 40: 10 × (3 × Gated DeltaNet + 1 × Qwen Sparse Attention), with an MoE block after each attention layer |
| Context | 256K | 1M native (AA lists 984K) |
| Input | Text and image | Text, image and video |
| Thinking | On/off | `reasoning_effort`: xhigh, high (default), low, off |
| Ollama tag | `qwen3.8:27b` (~18 GB) | `qwen4:35b-a3b` (~36–37 GB; `-q4_K_M` 37 GB, `-nvfp4` (MLX) 36 GB, `-bf16` 114 GB) |

Qwen4-35B-A3B is the only open-weight Qwen4 model so far. Qwen4-Max is API-only. A dense Qwen4
near 27–32B is rumoured but not confirmed.

## 2. Benchmarks

**Vendor** means Qwen's own card, as quoted by Neurohive, eesel and AgentsPulse, which agree with
each other. **AA** means independently measured by Artificial Analysis on Intelligence Index
v5.0.2 at xhigh effort.

| Benchmark | Qwen4-35B-A3B | Qwen3.8-27B | Δ | Source |
|---|---|---|---|---|
| DeepSWE v1.1 (agentic coding) | 61.8 | 42.2 | **+19.6** | Vendor |
| NL2Repo | 51.7 | 42.3 | +9.4 | Vendor |
| Terminal-Bench 4.1 | 21.2 | 5.6 | +15.6 | AA |
| FrontierCode-AA 2.0 | 16.1 | 14.9 | +1.2 | AA |
| APEX-Agents v1.1 | 59.0 | 47.5 | +11.5 | Vendor (Mercor leaderboard) |
| AutomationBench-AA | 57.9 | 48.2 | +9.7 | AA |
| AA-Briefcase v1.1 (Elo) | ~1485 | 1391 | +94 | AA |
| AA-Omniscience non-hallucination | 79.6% | 71.4% | +8.2 | AA |
| CritPt v2 | 13.5% | 4.0% | +9.5 | AA |
| GPQA | 86.9 | 89.2 | −2.3 | Vendor |
| HLE-Diamond | 11.1% | 15.3% | −4.2 | AA |
| **MLCR-AA (long-context reasoning)** | **5.6%** | **22.8%** | **−17.2** | AA |
| MMMU-Pro | 76% | 76% | 0 | AA |
| AA Intelligence Index v5.0.2 | 25 | 20 | +5 | AA |
| Output tokens per index task | ~205k | ~110k | **×1.9** | AA |
| SWE-bench Verified / Pro, BFCL, τ-bench | — | SWE-bench Pro 61.7 (vendor) | | No Qwen4 figure found |

**Watch out: "52 vs 25".** Blogs often say Qwen3.8-27B scores 52 and Qwen4 scores 25 on the AA
index. The 52 is from AA's v4 index (August). AA released v5 on 2026-10-27 with a different and
mostly private set of evaluations. On v5.0.2 the scores are 20 (Qwen3.8-27B) and 25 (Qwen4). Never
compare across index versions.

**Summary.** Qwen4 is clearly better at agentic coding and tool-driven work, which is what Capos
do. It is slightly worse on knowledge-heavy reasoning (GPQA, HLE), much worse on long-context
reasoning, and about twice as verbose.

## 3. What changed technically

1. **Dense to sparse MoE.** 256 experts per MoE block, with 8 routed and 1 shared expert per
   token. Only about 3B parameters run per token, so decoding is bounded by moving about 3B
   weights instead of 27B. That is the main reason it is fast on a laptop.
2. **Qwen Sparse Attention (QSA)** replaces full attention in the 1-in-4 attention layers. An
   indexer picks up to 512 groups of 4 tokens per query, so each query attends to at most about
   2,048 tokens. This makes a 1M context affordable (KV cache ~20 KB/token, about 2.7 GB at 128K).
   It is also the most likely cause of the MLCR-AA drop, because reasoning that needs many
   distant facts at once has to fit through a top-k selector.
3. **Hybrid linear attention is kept.** Three of every four layers are still Gated DeltaNet
   (linear-time recurrent layers), as in Qwen3.8.
4. **N-gram embedding table.** About 20B parameters cover about 10M frequent bigrams and
   trigrams, looked up in layer 2 (16 rows per token). This is memory used as a lookup table, not
   as compute. It explains why a "35B" model is about 37 GB at 4-bit. Unsloth can offload it to
   SSD; Ollama doesn't appear to support that.
5. **Built-in MTP drafter** (~2B) for speculative decoding: about 1.3× faster generation in
   llama.cpp, according to Unsloth.
6. **Graded thinking.** `reasoning_effort` replaces on/off thinking, and Qwen says thinking is
   "more concise across all effort levels" (AA's verbosity numbers at xhigh disagree).
7. **Not published:** training data, token counts, the RL recipe and a technical report. There is
   no documented tokenizer change.

## 4. What it means for Borgata's local crew

| Concern | Qwen3.8-27B today | Qwen4-35B-A3B | Effect |
|---|---|---|---|
| Weights in memory | ~18 GB | ~37 GB | Much less headroom on a 64 GB Mac; cap `num_ctx` |
| Decode speed (M-series Max, 4-bit) | Low tens of tok/s (my estimate, not measured) | 69–91 tok/s measured by Unsloth, ~118 with MTP; one user reports ~84 | Probably 3–4× faster per token |
| Tokens per task | 1× | ~1.9× at xhigh | Eats into the speed gain; test `high` and `low` |
| Long hits | Stable with D-060 context settings | MLCR-AA regression | Risk on long, many-turn Capo hits |
| Runtime maturity | Mature in Ollama | Days old: new chat template and tool-call parser | Earlier Qwen releases had tool-call parsing bugs and loops (ollama/ollama#14493) |
| Agentic coding | Baseline | +10–20 points on vendor and AA agentic benchmarks | The main reason to switch |

## 5. Evaluation plan (before switching)

Use Borgata's replay benchmark (`borgata bench run`, PROJECT.md §18) so both models face the same
jobs, harness and vetting:

1. Pin an explicit tag (`qwen4:35b-a3b-q4_K_M` or `-nvfp4`); don't rely on `:latest`.
2. Run three arms on 15–30 real completed jobs: `qwen3.8:27b` as today, Qwen4 at `high`, and
   Qwen4 at `low`. Use the same `num_ctx` and Capo limits for all three.
3. Measure:
   - vetting pass rate
   - convention match
   - malformed or looping tool calls per hit
   - output tokens
   - wall time and tok/s
   - peak memory
   - failures past 64K and 128K context
4. Over-sample long, many-turn hits to probe the long-context regression.
5. Switch only if the vetting pass rate is at least equal and tool-call failures are no worse.
   Keep the 27B as a fallback. Re-run after the next one or two Ollama releases.

Switching is a config change (`crew` models in `config/borgata.toml`) plus re-tuning the D-060
context settings. No core code changes.

## Sources

- [Neurohive: Qwen4-35B-A3B benchmarks, pricing and local setup](https://neurohive.io/en/news/qwen4-35b-a3b-open-model/)
- [eesel: Qwen 4 35B A3B review](https://www.eesel.ai/blog/qwen-4-35b-a3b-review)
- [AgentsPulse: Qwen 4 35B A3B benchmarks and architecture](https://agentspulse.github.io/tutorials/qwen-4-35b-a3b-benchmarks/)
- [Artificial Analysis: Qwen4-35B-A3B](https://artificialanalysis.ai/models/qwen4-35b-a3b)
- [Artificial Analysis: Qwen3.8-27B](https://artificialanalysis.ai/models/qwen3-8-27b)
- [Artificial Analysis: Intelligence Index v5](https://artificialanalysis.ai/articles/artificial-analysis-intelligence-index-v5)
- [Unsloth: Qwen4 docs](https://unsloth.ai/docs/models/qwen4)
- [QwenLM/Qwen4 README](https://github.com/QwenLM/Qwen4)
- [Sean Weldon: Qwen4-35B-A3B arrives on Hugging Face](https://www.sean-weldon.com/blog/2026-12-04-qwen4-35b-a3b-arrives-on-hugging-face-with-1m-context-and-day-0-local)
- [NYU Shanghai RITS: Qwen3.8-27B on one GPU](https://rits.shanghai.nyu.edu/ai/qwen3-8-27b-one-gpu/)
- [Simon Willison: Qwen 3.8 27B scores 52](https://simonwillison.net/2026/Aug/17/qwen-38-27b-scores-52/)
- [Ollama: qwen4 tags](https://ollama.com/library/qwen4/tags) · [Ollama: qwen3.8](https://ollama.com/library/qwen3.8)
- [ollama/ollama#14493](https://github.com/ollama/ollama/issues/14493): an earlier Qwen tool-call parser issue

To re-check once Hugging Face is reachable:
[Qwen/Qwen4-35B-A3B model card](https://huggingface.co/Qwen/Qwen4-35B-A3B) and
[HF blog](https://huggingface.co/blog/qwen4).
