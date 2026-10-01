---
name: handoff-quiet-ui
description: "In-progress work on branch feat-ui-2026 (2026-09-29) — what's done, what's left, exact next steps"
metadata:
  node_type: memory
  type: project
  originSessionId: bf4c16d3-a164-4cf4-b4f8-c1d328aa6e72
  modified: 2026-09-29T23:10:38.647Z
---

Branch `feat-ui-2026` (main checkout). Commit 2612bdb (UI redesign, #63) is local only: the
GH_TOKEN in .envrc got 401 — Don must put a fresh one in before push/PR/merge.

Uncommitted work on top (Don's 2026-09-29 requests), all written, lint + pyright clean:
1. Read-only folders: `recruiter.survey` refuses with a clear fix (`_read_only`); `_init_repo`
   catches OSError/timeouts; duplicate id/path checked before `git init` (`_check_free`).
   (~/monix is dr-xr-xr-x; ~/Desktop/p/calculator is fine.)
2. Local-first (D-035, not yet written): every surveyed racket defaults to front `local`,
   detected host is only a note. Settings has "Where work goes" (`front` flag in
   books/actions.py parse_flags/set_flags; non-local needs an origin remote).
3. Paused = silent (D-033, not yet written): p1.py `_P1_RACKET` + critical_job skip paused
   (Omertà/forbidden/db still fire); Underboss guards.racket refuses paused (paused_ok for
   resume); roll_call/read_kickups/brief/Morning Word skip paused; Books board/shell hide
   paused flags; migration 008 adds family_sitdowns.racket_id (raise_family_sitdown takes it).
4. Sit-down dedupe (D-034, not yet written): consigliere/guards.no_repeat_sitdown (one open
   per job / racket-wide, max 3) in call_sitdown; review.py skips if one is open.
5. Bank fix: Books close writes bank_detail {by: don} so the engine never auto-reopens it.
6. Top bar: Bank and family are explained popovers (`details.pop` in _family.html); one
   "Working ▾" menu with Lay low / Lay low now.
7. Home redesign: ambient glow, glass panels, Underboss orb, chat thread with typing dots,
   composer via htmx (`/ask` returns _questions.html on HX-Request), `md` filter in web.py,
   count-up/typewriter/greeting in books.js.

Next steps, in order:
- `UV_SYSTEM_CERTS=1 uv run pytest -q -m "not live"`; known break: tests/test_books_home.py
  test_add_racket_flow expects `<option selected>github</option>` — now local by design.
  Fix expectations, keep required strings.
- Add tests: read-only survey, front switch (needs origin), paused silence (p1, roll_call,
  shell), no_repeat_sitdown (guards test), bank_detail on Books close.
- `uv run borgata db migrate` (008), restart (`borgata stop && borgata start`), screenshot check.
- Write D-033/D-034/D-035 in docs/DECISIONS.md; commit; push/PR/merge once token works.

**Why:** Don switched the session to the local model mid-task; this is the resume point.
**How to apply:** start here, don't redo finished items. See [[local-session-rules]].
