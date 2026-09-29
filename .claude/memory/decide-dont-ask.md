---
name: decide-dont-ask
description: Don wants Claude to act on its own recommendation instead of stopping to ask; asking cost a lost Saturday (2026-09-28)
metadata:
  type: feedback
---

When Claude has a recommended option, it should take it and keep going, then report what it chose. Don't stop with a question when one option is clearly better — Don was unavailable and a whole day of work was lost waiting ("we lost lot of tokens on sat because you didn't make the recommendation decision like I had asked you to").

**Why:** Don explicitly delegated decisions ([[autonomy-mandate]]) and isn't watching the session.
**How to apply:** only stop for something truly blocked (a permission the harness won't grant, a destructive action on Don's own data); otherwise pick the recommendation, log it in docs/DECISIONS.md if it's material, and continue. If a safety check blocks an action, try the safe alternative immediately (e.g. a fresh branch in the main checkout) rather than waiting for Don.
