# Jimmy — decisions

Jimmy's audit trail, kept apart from the family's (`docs/DECISIONS.md`). D-051 to D-058 started there and moved here unchanged except for the notes marking what was later superseded. New entries are `J-NNN · date · area`, followed by **Decision / Why / Undo**. The spec is [`README.md`](README.md).

---

### D-051 · 2026-10-25 · Audience: Jimmy talks back
**Decision:** Don can speak to the Underboss. The role stays Underboss; his name is Jimmy, and the ear accepts an utterance only when that name is in it (a leading "Hey Jimmy" is stripped; a short follow-up window does not need the name). The ear is Parakeet TDT 0.6B v3 on the Neural Engine and the mouth is Kokoro-82M. The brain is the existing Underboss crew, one bounded turn on the existing agent lane, checkpoint thread `audience`. Personal memory is a separate dossier namespace `notebook`; the scheduled tick, the Morning Word and orders cannot read or write it. Family tools and notebook tools are bound to different namespaces, and `answer_don` cannot close an Audience question. `borgata stop`, lay low, and a Books mute close the mic. Ambient speech that does not say his name is transcribed locally and dropped; it is not ledgered.
**Why:** Don wanted the other half of Borgata, a personal assistant, without a second copy of Qwen and without mixing private notes into the family dossier. Stock wake-word models do not know "Jimmy", and training one was out of this slice. A speech-to-speech model would drop the guarded tools.
**Undo:** `src/borgata/audience/`, migration `014_audience.sql`, the `notebook` namespace, `questions.channel` / `questions.spoken`.

### D-052 · 2026-10-25 · Jimmy looks things up when the question needs it
**Decision:** `web_search` and `web_read` are Borgata tools, so the local crew and Claude Code call the same code. The model decides whether a question needs the live web. The tools refuse unless Don has an open question, scan the query and the page for secrets first, and stop after four lookups. Search goes out through `ddgs` (no key). Reading a page is public https only.
**Why:** Don asks things like the weather. Claude's own web search is not available on a local model, and an agent tick on Claude Code is given no built-in tools. Capo web search stays an associate, off until a racket enables it.
**Undo:** `src/borgata/websearch.py` and the two tools in `underboss/agent/tools.py`.

### D-054 · 2026-10-25 · An Audience turn answers once
**Decision:** a failed web search or page read counts toward the four-lookup cap. An Audience turn has six steps. If that turn ends with the question still open, Jimmy says he does not have a clean answer, and the engine does not start the same turn again.
**Why:** "What movies are playing near me?" ran six full turns of searching (about six minutes, 340k input tokens on `qwen3.8:27b`) because failed lookups did not count and a turn that never called `answer_audience` left the question open.
**Undo:** `web_search` / `web_read` counting only successes; `STEPS = 12`; `_wrap_up` leaving an open question.

### D-055 · 2026-10-25 · Jimmy thinks
**Decision:** `underboss_think` is on. Jimmy's Audience turns and his family ticks pass `reasoning=True`, so Qwen thinks and the thought stays out of the tool call. The Consigliere's switch is unchanged.
**Why:** Don asked for Jimmy to think. It had been off so a summary step would stay about twice as fast.
**Undo:** `underboss_think = false` and `reasoning=False` in `underboss/agent/runner.py`.

### D-056 · 2026-10-25 · Let him finish, and search Google
**Decision:** the ear waits 1.7 s of quiet before it decides the question is over, and a softer rest of the sentence still counts as speech. Web search asks Google first. Page reads go through curl. ddgs skips certificate verification because this machine's TLS intercept makes a verified search come back empty.
**Why:** Don was cut off mid-question, and lookups for scores and games returned no results even though Google had them.
**Undo:** `silence_ms` 900 and the peak gate in `hearing.py`; `DDGS(verify=True)` and urllib in `websearch.py`.
*Note (2026-10-28):* a pause mid-sentence was still ending the turn. The quiet wait is 3.2 s.

### D-057 · 2026-10-25 · The next turn can hear the last one
**Decision:** an Audience brief includes the last six answered exchanges. "Again" and "that song" are answered from that, not from a claim that the chat is gone. Something Don will want next week is written in the notebook.
**Why:** Jimmy wrote Don a song, and the next turn could not see it. Each turn starts a new prompt. The song was only in the questions table.
**Undo:** `_recent` in `audience/turn/shell.py`.

### D-058 · 2026-10-25 · He decides the pause, Cognee decides the memory
**Decision:** `answer_audience` sets `follow` to high, mid, or low. High keeps the mic open without saying Jimmy. Mid asks "Do you need anything else?" and then keeps it open. Low, or Don saying no, closes it until he says Jimmy. After every three answered exchanges the ear gives Cognee the new chat (`remember` on dataset `jimmy`). Cognee decides what is kept. Jimmy does not. Recall is in the brief and on a `recall` tool. The markdown notebook is not on the Audience turn. Cognee's model and embeddings are local Ollama, and the pass waits while an Underboss hit is running.
**Why:** Don wanted a conversation when Jimmy expects a reply, and a memory book that chooses for itself what is worth keeping.
**Undo:** `questions.follow` (migration 015), `audience/memory.py`, the follow branch in `audience/ear/loop.py`.
*Note (2026-10-27):* the follow half stands. The memory half (Cognee every three exchanges) is superseded by J-002.

### D-053 · 2026-10-25 · Jimmy's voice, the name, and where Don is
**Decision:** the mouth is Kokoro-82M, voice `am_michael`. spaCy cannot load on this Python, so English phonemes come from espeak and Kokoro still speaks. The Mac voice (Reed, then Rocko, Eddy, Daniel) is only the backup if Kokoro itself fails. The ear treats recognizer near-misses ("Jimmie", a leading "Jim") as his name, and keeps the audio just before the voice rises so the start of the name is not cut off. An Audience brief includes where Don is — city and coordinates from `https://ipwho.is/`, cached for 30 minutes in `place.json`. The IP is not stored. Weather and near-me questions use that place and do not ask which city.
**Why:** Don heard a robotic female voice, had to say "Jimmy" two or three times, and a weather question took minutes because the model had no place to search.
**Undo:** `place.py`, `choose_voice` in `audience/ear/speech.py`, the near-miss list in `audience/ear/jimmy.py`.

### J-001 · 2026-10-27 · Jimmy is his own module, with his own docs and prompts
**Decision:**
- Jimmy's spec, decisions and roadmap live in `docs/jimmy/`, and his prompts in `config/jimmy/prompts/` (`audience.md` moved from `config/underboss/prompts/`).
- `PROJECT.md` §8.10 and D-051 to D-058 in the family log are now pointers here.
- Only `cli_audience`, `agent_mcp` and `books/routes/jimmy` may import `borgata.audience`, and a test enforces that.

**Why:** Don wants to move and improve the personal assistant on its own, without editing the coding family's spec.
**Undo:** move the files back. Drop `test_only_jimmys_doors_import_jimmy`.

### J-002 · 2026-10-27 · Short memory by day, long memory by night (supersedes D-058's memory half)
**Decision:**
- The ear no longer writes Cognee every three exchanges.
- Each turn's brief has two short-memory layers, both read straight from `questions`: today so far (one line per exchange, capped at 2500 characters) and the last six exchanges in full. It also has what the nightly digest knows: the notebook pages `jimmy/character`, `profile`, `people` and `ongoing`, capped at 3500 characters.
- `borgata jimmy digest` runs at 03:30 under launchd (`jimmy-digest`). It waits up to 30 minutes for a running local agent hit, then asks local Qwen once for a pydantic-validated digest, with one retry. It writes the pages through the Omertà-checked notebook tools and gives Cognee the whole day as one document.
- If the model fails, the day page is still written.
- The digest builds Jimmy's own character: how to be with Don, and how Don talks to each person.

**Why:**
- A Cognee pass every three exchanges loaded Qwen right when Don was likely to ask again.
- Memory chosen one exchange at a time can't see patterns across a day.
- Don asked for Jimmy to know him "like Jarvis knows Tony".

**Undo:** `memory.due` / `kick` and `_file_memory` in `ear/loop.py` (in git history); remove `audience/digest.py` and the `jimmy-digest` plist.

### J-003 · 2026-10-27 · The Jimmy tab, and a trace that joins ear and brain
**Decision:**
- The Books has a Jimmy tab (`/jimmy`). It shows each turn as a horizontal circuit (wake, you, ear, queue, brain with tool branches, handoff, mouth) with millisecond timings, a waterfall, recent turns, the engine comparison, the ear log, memory and setup.
- Ear spans carry `borgata.question`, and an Audience turn claims its question (`questions.hit_id`, migration 016), so the ear's spans and the turn's spans join.
- Trace timestamps are in milliseconds.
- The trace stores timings, counts and backend names, never words, prompts or audio.
- The monitor only reads.

**Why:**
- Don wants to see where a turn's time goes.
- The first trace showed up to 10 seconds of "queue" (the engine's tick), which had been invisible.

**Undo:** `audience/monitor.py`, `books/routes/jimmy.py`, the `_jimmy*` templates, and the `jm-*` CSS. Migration 016 stays (never edit an applied migration).

### J-004 · 2026-10-27 · Switchable engines, and LFM3-Omni-2B at the front — **review, Don**
**Decision:**
- **The switch.** Ear (`parakeet` | `lfm`), brain (`qwen` | `lfm`) and mouth (`kokoro` | `lfm`) are chosen in the Jimmy tab. The choices are stored as family keys over the config defaults and ledgered as `jimmy_backends`. The ear swaps engines without closing the mic.
- **Fallback.** If LFM can't load, the slot falls back to Parakeet or Kokoro, and the turn's label records what really ran.
- **The front of house.** With brain `lfm`, LFM3-Omni-2B may answer small talk itself, and only that.
  - A regex in code sends anything about work, family state, memory, the world, time or people to Qwen without asking LFM.
  - Errors, empty answers, answers over 240 characters and answers Omertà refuses also go to Qwen.
  - An LFM answer is ledgered (`audience_answered_by_lfm`, `answered_by = 'lfm'`) and starts no whisper.
- **Loading.** LFM loads through Transformers with `trust_remote_code=True` (extra `lfm`), with the full bfloat16 weights and its whole 32K context, at Don's request: no quantized build.

**Why:**
- Don wants to try LFM's fast speech and tool calls without losing the Parakeet, Qwen and Kokoro pipeline, and to compare the two setups from logs.
- The front-of-house guard is code because a 2B model must not answer family questions.

**Pinned and measured (2026-10-27):**
- `lfm_model` is `repo@revision`, pinned to `ce2458cb…`, because the checkpoint runs its own code.
- The Hub download trusts the macOS store (`truststore`), because this Mac's TLS proxy breaks certifi. Verification stays on.
- The ear loads and warms LFM when Don switches to it. A first call takes about 10 s; warm, it is quick:

| Step | Warm time |
|---|---|
| Transcribe a sentence | 0.2–0.6 s |
| Speak 4.8 s of audio | about 2 s |
| Front-of-house answer | under 1 s |

- In the smoke test LFM answered "how many jobs are blocked" itself instead of calling `ask_jimmy`. The code rule sends that question to Qwen before LFM sees it, which is why the rule is code.

**Open for Don:** whether the front rule should be stricter or looser.

**Undo:** set all three slots back to the defaults (`parakeet`, `qwen`, `kokoro`); remove `audience/backends.py`, `ear/lfm.py`, `ear/front.py` and the `lfm` extra.

### J-005 · 2026-10-29 · Gmail, Chat, and Calendar
**Decision:** Jimmy reaches Don's Google account with one OAuth client. The client id, client secret, and refresh token live in the Keychain (`google_client_id`, `google_client_secret`, `google_refresh_token`). The grant is `gmail.modify`, `calendar.events`, `chat.messages`, `chat.spaces.readonly`, and the email identity scope, so a later send, post, or reminder does not need a second consent. Audience tools are `mail_search`, `mail_send`, `chat_recent`, `chat_send`, `calendar_upcoming`, and `calendar_add`. They run only while an Audience question is open, four calls a turn, and a failed call counts. Outgoing text is scanned before it leaves. The ledger records the kind and the count. `borgata jimmy google setup`, `connect`, and `read` are how Don connects and checks. The read command is the check; it does not send.
**Why:** Don wants Jimmy to see mail, Chat, and the calendar, and later to add a reminder or send. The token is stored once.
**Undo:** remove `audience/google.py`, the six tools, and the three Keychain accounts.

### J-006 · 2026-10-29 · Outlook, Teams, and Outlook calendar
**Decision:** Jimmy reaches Don's Microsoft account with one Entra public client. The application id, optional client secret, tenant, and refresh token live in the Keychain (`microsoft_client_id`, `microsoft_client_secret`, `microsoft_tenant`, `microsoft_refresh_token`). The delegated grant is `User.Read`, `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite`, and `Chat.ReadWrite`, plus the sign-in scopes, so a later send, post, or reminder does not need a second consent. `Chat.ReadWrite` is 1:1 and group chats. Channel history stays out. The same six Audience tools read whichever account is connected and label the lines. A write names `outlook` or stays on Google. They run only while an Audience question is open, four calls a turn, and a failed call counts. Outgoing text is scanned before it leaves. The ledger records the kind and the count. `borgata jimmy microsoft setup`, `connect`, and `read` are how Don connects and checks. The read command is the check; it does not send.
**Why:** Don wants Outlook and Teams the same way as Gmail and Chat. The token is stored once, and the brain keeps one tool shape.
**Undo:** remove `audience/microsoft.py`, the Microsoft branch of the six tools, and the four Keychain accounts.

### J-007 · 2026-10-29 · An answer ends the turn
**Decision:** a successful `answer_audience` is in the shell's `final_tools` (`audience/turn/shell.py`), so the wrap-up runs in code and the model is not asked for a closing `end_tick` step. The wrap-up it runs is the one that was always there: it writes `audience_turn_end` and, if the question is still open, the "I don't have a clean answer yet." line. A refused second answer (D-054) and a model that never answers both stay on their current paths, and the template fallback is unchanged.
**Why:** every turn asked the model once more — for an `end_tick` after it had already answered — about 4 s on `qwen3.8:27b`. The answer carries everything the close needs, so the close is code, not a call.
**Undo:** drop `answer_audience` from `final_tools`, restoring the extra model step.

### J-008 · 2026-11-26 · Jimmy's replies are checked in code
**Decision:** `audience/checks.py` holds the rules, and two places use them. `front.decide` hands LFM's reply to Qwen when it echoes Don (70% of its words are his), starts with a speaker label (`Don:`, `Jimmy:`), or calls Don Jimmy (", Jimmy."). Questions about live facts (weather, news, scores, markets, prices, movies, traffic, flights) go to Qwen before LFM is asked, even when Don lets LFM answer everything, because LFM has no tools. `answer_audience` refuses an answer that narrates about Don ("Don has…", "… for Don.") or plans what to say ("I'll suggest…"). It also refuses one that says something was noted, added or sent unless a write tool succeeded in this turn (read from the ledger since `audience_woken`). The model gets the refusal and answers again; the existing fallback still covers a model that never does.
**Why:** 68 exchanges from 2026-09-29 to 2026-11-19 showed every one of these. Examples: "Don: Hi Jimmy.", "Bye, Jimmy.", a made-up "clear and sunny" on a rainy day, "Book recommendation for Don. He's in a reflective mood…" with no book, and "Got it. 11am meeting tomorrow, noted." with nothing written (#105).
**Undo:** remove the `checks` calls from `front.decide` and `answer_audience`.
