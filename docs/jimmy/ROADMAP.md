# Jimmy — next phase

None of these are built. Each one gets its own issue before work starts. All of them follow Jimmy's rules:

- Read-only first.
- Tokens in the Keychain.
- Omertà on everything that comes in.
- Timings, not words, in the trace.
- The nightly digest decides what is kept, through `jimmy/people` and `jimmy/ongoing`.

| | Feature | Notes |
|---|---|---|
| A | **Google Chat and Gmail, read** | OAuth with the refresh token in the Keychain, read-only scopes. A `mail_search` / `chat_recent` tool on the Audience turn. The digest folds threads into people and ongoing. |
| B | **Teams and Microsoft mail, read** | Microsoft Graph with delegated read scopes and the token in the Keychain. Same tool shape as A, so the brain doesn't care which host it is. |
| C | **Task board for ongoing things and reminders** | Jimmy's own list, separate from racket jobs: add, done, snooze, remind-at. A reminder is spoken when the ear is idle and shows on the Jimmy tab. Every change is ledgered. |
| D | **Fix iMessage** | The current reader doesn't work. First find out why (likely Full Disk Access for `chat.db`, or the schema's `attributedBody`), then make it read-only through the same tool shape. |
| E | **WhatsApp, read** | No official local API. Options are the desktop app's local store or a linked-device bridge; pick one only after checking terms and what stays on the machine. |

Also queued, from the LFM work:

- Pin the `LiquidAI/LFM3-Omni-2B` revision, because it loads with `trust_remote_code=True`.
- Try LFM as the whole voice loop (audio in to audio out) for small talk, with Qwen called as a tool. The front-of-house rule stays code.
- Use a few weeks of the Compare table to decide each slot's default.
