# Jimmy — Don's personal assistant

Jimmy is the Underboss's name, and the voice Don talks to. This folder is Jimmy's own spec, decisions and roadmap, kept apart from the coding family (`docs/PROJECT.md`) so he can be moved and improved on his own. An **Audience** is one spoken question and its answer.

- Spec: this file.
- Decisions: [`DECISIONS.md`](DECISIONS.md) (D-051 to D-058, which started in the family log, then J-001 onward).
- Next phase: [`ROADMAP.md`](ROADMAP.md).

## 1. Where Jimmy ends and the family begins

Jimmy's code is `src/borgata/audience/`, and his prompts are `config/jimmy/prompts/`. Only three modules may import him (`tests/test_import_rules.py::test_only_jimmys_doors_import_jimmy`):

| Door | Why |
|---|---|
| `borgata.cli_audience` | `borgata audience …` and `borgata jimmy digest` |
| `borgata.agent_mcp` | Audience turns on Claude Code get Jimmy's tools |
| `borgata.books.routes.jimmy` | the Jimmy tab |

Jimmy borrows these from the family, and the family borrows nothing back:

- **The agent lane and crew.** An Audience turn is a hit with `role = 'underboss'`, so it shares the one agent lane and never loads a second Qwen.
- **The guarded shell.** `underboss/agent/shell.py`, with tools whose guards are code.
- **Omertà.** Every transcript, answer and notebook page is scanned.
- **The ledger.** Every state change writes a row.
- **The notebook.** A dossier namespace of its own. The scheduled tick, the Morning Word and orders cannot read or write it.

Racket isolation holds: Jimmy reads the family only through the Underboss's tools (kick-ups and the Books' state), never racket dossiers or turf.

## 2. One turn, stage by stage

```
wake ─ you ─ ear ─ queue ─ brain ─┬─ handoff ─ mouth
                                  ├─ tool: web_search
                                  ├─ tool: mail, chat, calendar
                                  └─ tool: recall
```

| Stage | What runs | Trace span |
|---|---|---|
| wake | Name check on the transcript ("Jimmy", plus near-misses) | `ear.wake` |
| you | Don talking, until 3.2 s of quiet | `ear.capture` |
| ear | Speech to text: Parakeet TDT 0.6B on the Neural Engine, or LFM | `ear.stt` |
| queue | Waiting for the agent lane and the engine's next tick (up to 10 s) | from `questions.created_at` to `hits.started_at` |
| brain | The Audience turn on Qwen: chat steps, tools, tokens | `chat`, `execute_tool` |
| front | LFM answers small talk itself (only when the brain is `lfm`) | `ear.front` |
| handoff | From the written answer to the mouth starting | |
| mouth | Kokoro-82M (`am_michael`), or LFM speech | `ear.speak` |

Spans go to `~/.borgata/logs/trace.jsonl` with OpenTelemetry GenAI names and millisecond timestamps. Ear spans carry `borgata.question`. The turn claims its question (`questions.hit_id`, migration 016), so the two halves join. **The trace records timings, counts and backend names, never words, prompts or audio.** Overheard speech that doesn't say "Jimmy" is recorded only as `ear.dropped` with its STT time.

## 3. Memory: short and long

| Layer | What | Written | Read |
|---|---|---|---|
| Recent | The last six exchanges, in full | as they happen (`questions`) | every turn |
| Today | Every exchange since local midnight, one line each, capped at 2500 chars | as they happen | every turn |
| Known | Notebook pages `jimmy/character`, `jimmy/profile`, `jimmy/people`, `jimmy/ongoing` | nightly digest | every turn |
| Memory book | Cognee graph, dataset `jimmy` | nightly digest | brief and the `recall` tool |
| Morning | `jimmy/morning` | nightly digest | the Jimmy tab |
| Day page | `day/<date>` | nightly digest, always (fallback too) | `recall`, Don |

Nothing writes Cognee during the day, so a memory pass never competes with Don's next question for the agent lane.

**Nightly digest** (`borgata jimmy digest`, launchd `jimmy-digest` at `digest_hour:30`, default 03:30):

1. It reads every exchange since the last run (family key `jimmy_digest_through`).
2. It waits up to `digest_wait_min` minutes while a local agent hit is running.
3. It asks local Qwen once for a JSON digest (pydantic `Digest`), with one retry, using `config/jimmy/prompts/digest.md`. The digest holds:
   - Jimmy's own character ("how to be with Don").
   - Don's profile and patterns.
   - The people Don talks to, and how he talks to each.
   - What's ongoing.
   - A morning note.
4. It writes the notebook pages through the Omertà-checked notebook tools. A page with a secret is skipped. If the model fails, the deterministic fallback still writes the day page.
5. It gives Cognee the whole day as one document.
6. It ledgers `jimmy_digest` and advances the mark.

`--fallback` skips the model.

## 4. Engines, and switching them

There are three slots, each chosen in the Jimmy tab's Setup and stored as family keys (`jimmy_ear`, `jimmy_mouth`, `jimmy_brain`; ledgered `jimmy_backends`). Config holds the defaults (`[audience] ear / mouth / brain`). The running ear picks up a change within a tick, without closing the mic.

| Slot | Options |
|---|---|
| Ear | `parakeet` (default) · `lfm` |
| Brain | `qwen` (default: every question goes to the Audience turn) · `lfm` (LFM answers small talk at the front, everything else goes to Qwen) |
| Mouth | `kokoro` (default) · `lfm` |

Each turn records which engine actually ran. If LFM can't load, the slot falls back to Parakeet or Kokoro and the label says so, so the comparison table in the tab is honest.

**LFM3-Omni-2B** (`LiquidAI/LFM3-Omni-2B`, 2.2B params, audio in and 24 kHz speech out, tool calls in the qwen3_coder format). It loads through Transformers with `trust_remote_code=True` on MPS, with the full bfloat16 weights (not the 4-bit MLX build or any quantized build) and the model's whole 32K context. Output caps are only safety stops: 1024 tokens for a transcript, and speech sized to the sentence. Install it with `uv sync --extra audience --extra memory --extra lfm` (uv removes any extra you leave out); the weights download on first use.

**The front-of-house rule is code** (`audience/ear/front.py`):

- A regex sends anything about work, family state, memory, the world, time or people straight to Qwen, and LFM is never asked.
- LFM may only answer small talk, up to 240 characters.
- An escalation, error, empty answer or over-long answer goes to Qwen.
- An LFM answer is Omertà-checked, ledgered (`audience_answered_by_lfm`, `answered_by = 'lfm'`) and starts no whisper.

## 5. The Jimmy tab

`/jimmy` in the Books. It has:

- **Live flow.** The latest turn as a horizontal circuit of stages, with tool branches under the brain and a waterfall bar. It polls every 3 s while the tab is visible, and clicking a recent turn replays it.
- **Stats.** Today's questions, plus median time to voice, brain time and STT time, and how much overheard speech was dropped.
- **Compare engines.** Per-backend medians from the logs.
- **Ear log.** Timings only.
- **Memory.** What the digest knows, the morning note, and the next run.
- **Setup.** The three engine slots, plus what's installed.

## 6. Commands and config

```bash
uv sync --extra audience --extra memory --extra lfm   # Parakeet + Kokoro, Cognee, LFM3-Omni-2B
# name every extra you want: uv sync removes the ones left out
uv run borgata audience run        # the ear (launchd: audience)
uv run borgata jimmy digest [--fallback]
uv run borgata jimmy google setup client_secret.json
uv run borgata jimmy google connect
uv run borgata jimmy google read
uv run borgata jimmy microsoft setup <application-id>
uv run borgata jimmy microsoft connect
uv run borgata jimmy microsoft read
```

`[audience]` in `config/borgata.toml`: `name`, `followup_s`, `conversation_s`, `voice`, `ear`, `mouth`, `brain`, `lfm_model`, `lfm_voice`, `digest_hour`, `digest_wait_min`.

## 7. Ear, mouth and mute details

- **Name.** The utterance counts only if it contains "Jimmy". A leading "Hey Jimmy" is stripped, and near-misses ("Jimmie", a leading "Jim") count. The audio just before the voice rises is kept, so the name isn't cut off.
- **Follow-up.** `answer_audience` sets `follow`:
  - High: the mic stays open without the name.
  - Mid: Jimmy asks "Do you need anything else?" and then keeps it open.
  - Low, or Don saying no: it closes until Don says "Jimmy" again.
- **Audio.** Audio stays in memory. A temp wav exists only while a runner needs a file, and it is deleted before the function returns.
- **Mouth.** A normal reply is a sentence or two. A song, poem or story is spoken in full, up to 1600 characters.
- **Mute.** Family key `audience_muted`, lay low, and `borgata stop` close the mic. A written answer still lands if the mic closes mid-turn. The ear writes the `audience_ear` heartbeat.
- **The live world.** `web_search` and `web_read` are on the turn: four lookups (failures count), six steps, and secret scans before anything leaves the machine. Don's place comes from a cached public IP lookup; the IP itself is not stored.
- **Google.** Gmail, Chat, and Calendar. The client and the refresh token are in the Keychain. The grant can send mail, post in Chat, and create an event. A turn may call these tools four times. What comes back is scanned, and the ledger stores the kind and the count.
- **Microsoft.** Outlook mail, Teams chats, and the Outlook calendar. The Entra application id and the refresh token are in the Keychain. The grant can send mail, post in a chat, and create an event. It does not read team channel history. The same tools cover both accounts and label each line.
