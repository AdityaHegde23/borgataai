#!/usr/bin/env bash
# overnight.sh — run the 2026-10-28 Jimmy night on the local crew only (qwen via Ollama).
#
# Usage: scripts/overnight.sh [--until HH:MM] [--no-push]
#
# 1. J0 (the eval harness) alone, on agent/night-eval.
# 2. Two lanes, one after the other (Ollama serves one request at a time for the local model, and
#    two conversations sharing the slot would evict each other's prompt cache; D-060),
#    each on its own branch built from night-eval: Lane A (agent/night-a) speed and voice,
#    Lane B (agent/night-b) tasks, Mac apps and the day. Each lane runs its task list in
#    order; then LOOP.md alternates between the lanes until the deadline, a SATISFIED
#    file, or three runs in a row with no commit on that lane.
# 3. A morning summary, an Omertà check (gitleaks) on each branch, then a push of the
#    lane branches to origin (never main, never a merge).
#
# Every hit goes through scripts/qwen-capo.sh: allowlisted env, ANTHROPIC_BASE_URL at
# Ollama, every model alias mapped to qwen, no --dangerously-skip-permissions.
set -uo pipefail

night=2026-10-28
until_hm=07:30
push=1
lanes=""
while [[ $# -gt 0 ]]; do
  case $1 in
    --until) until_hm=$2; shift 2 ;;
    --no-push) push=0; shift ;;
    # Restart mid-night: skip J0 and run these lanes in this order, e.g.
    # --lanes "night-b:J16,J17 night-a:J3,J4"
    --lanes) lanes=$2; shift 2 ;;
    *) echo "usage: $0 [--until HH:MM] [--no-push] [--lanes 'slug:J1,J2 ...']" >&2; exit 2 ;;
  esac
done

repo=$(git rev-parse --show-toplevel) || exit 1
cd "$repo"
base="overnight/$night"
dir="overnight/$night"
turf_root="$(dirname "$repo")/$(basename "$repo")-turf"
logs="$turf_root/logs/overnight-$night"
shared="$turf_root/night"   # research clones and eval reports; ../night from a lane's worktree
mkdir -p "$logs" "$shared/research" "$shared/evals"
runner_log="$logs/runner.log"

log() { printf '%s %s\n' "$(date '+%H:%M:%S')" "$*" | tee -a "$runner_log" >&2; }

deadline=$(date -j -f '%Y-%m-%d %H:%M' "$(date +%Y-%m-%d) $until_hm" +%s)
(( deadline <= $(date +%s) )) && deadline=$(( deadline + 86400 ))

TASK_MIN=90     # wall clock per task hit
LOOP_MIN=90     # wall clock per loop iteration
MIN_LEFT=20     # don't start a hit with less than this left
FOCUS="Work fast: every step is slow on this machine. Read only the files the task names \
and what they import directly; no surveys of the codebase. Make your first edit within 10 \
steps. Commit as soon as one piece works and tests pass, then keep going; uncommitted work \
is lost when the clock runs out. Never write that tests pass unless you ran them in this \
session; the runner re-checks every hit. Shell: you are already in the worktree, so run \
plain commands (uv run pytest -q tests/test_x.py, git add -A, git commit -m \"...\"); no \
git -C, no .venv/bin paths, no \$(...) or heredocs, and only tail, head, grep or wc after a \
pipe. A declined command means that form is not allowed, not that the shell is off: retry \
it in the plain form."

replies="$shared/TASK-REPLIES.md"   # one section per hit, written by the hit; the runner adds its check
CLOSE="## Before you stop (required)
1. **Rethink.** Re-read the task above and its acceptance list, then read your whole diff
   (git diff and git log on this branch). Ask: does it do exactly what was asked? What would
   break it? Did anything else stop working? Fix what you find.
2. **Validate for real.** Run uv run pytest -q, uv run ruff check . and uv run pyright yourself,
   fix every failure, and commit. Only then is the task done.
3. **Report.** Append a section to $replies (create it if missing) headed
   \"## @LABEL@ · <one-line title>\" with: **Status** (done, partial or blocked); **What I did**
   (files and behaviour); **How I validated** (the exact commands and their last result lines);
   **Doubts and what's left**; **Questions for Don**. Be plain and honest: partial is fine,
   a false \"done\" is not. The runner re-runs the checks and adds its own line under yours."
export QWEN_CAPO_ADD_DIR="$shared"
export QWEN_CAPO_HARNESS=qwen   # Qwen Code, not Claude Code (D-062)
export QWEN_CAPO_ALLOW="WebFetch
Bash(uv add*)
Bash(uv remove*)
Bash(uv lock*)
Bash(uv run python*)
Bash(uv run borgata jimmy*)
Bash(uv run borgata db migrate*)
Bash(git log*)
Bash(git show*)
Bash(git checkout -- *)
Bash(git revert*)
Bash(git clone --depth 1 *)
Bash(ls*)
Bash(mkdir*)
Bash(swift *)
Bash(swiftc *)
Bash(xcrun *)
Bash(ollama list*)
Bash(ollama show*)
Bash(ollama ps*)"

preflight() {
  git rev-parse --verify -q "$base" >/dev/null || { log "no branch $base"; exit 1; }
  curl -fsS http://localhost:11434/api/tags >/dev/null || { log "Ollama is not running"; exit 1; }
  local slots; slots=$(launchctl getenv OLLAMA_NUM_PARALLEL)
  [[ $slots == 1 ]] || log "warning: OLLAMA_NUM_PARALLEL is '${slots:-unset}', expected 1 (D-060)"
  log "stopping the family so the Capos have Ollama to themselves"
  UV_SYSTEM_CERTS=1 uv run borgata stop >>"$runner_log" 2>&1 || log "borgata stop failed; continuing"
}

kill_tree() {
  local pid=$1 child
  for child in $(pgrep -P "$pid"); do kill_tree "$child"; done
  kill -TERM "$pid" 2>/dev/null
}

# verify_hit <slug> <label>: the runner's own check; a hit's word on its tests isn't evidence
# (a Qwen Code J1 wrote "all green" without ever running them; D-062). Uncommitted work is
# kept as a patch, then cleared so the next task starts from the branch.
verify_hit() {
  local slug=$1 label=$2 turf="$turf_root/$1" tests lint
  [[ -d $turf ]] || return 0
  if [[ -n $(git -C "$turf" status --porcelain) ]]; then
    git -C "$turf" add -A && git -C "$turf" diff --cached >"$logs/$slug-$label.uncommitted.patch"
    git -C "$turf" reset -q --hard && git -C "$turf" clean -qfd
    log "[$slug] $label left uncommitted work: saved $slug-$label.uncommitted.patch"
  fi
  tests=$(cd "$turf" && UV_SYSTEM_CERTS=1 uv run pytest -q -p no:cacheprovider 2>&1 | tail -1)
  lint=$(cd "$turf" && uv run ruff check . >/dev/null 2>&1 && echo clean || echo errors)
  log "[$slug] verify after $label: pytest: $tests; ruff: $lint"
  printf '\n> **Runner check after %s** (%s): pytest: %s; ruff: %s; commits this hit: +%s\n' \
    "$label" "$(date '+%H:%M')" "$tests" "$lint" "${LAST_COMMITS:-0}" >>"$replies"
}

# run_hit <slug> <base> <minutes> <label> <prompt-file>
run_hit() {
  local slug=$1 from=$2 minutes=$3 label=$4 prompt=$5
  local before after start pid elapsed status
  before=$(git rev-parse -q --verify "agent/$slug" || echo none)
  start=$(date +%s)
  log "[$slug] start $label (limit ${minutes}m)"
  # Local steps are slow: hits that surveyed the codebase first ran out the clock (D-061).
  { printf '%s\n\n' "$FOCUS"; cat "$prompt"; printf '\n\n%s\n' "${CLOSE//@LABEL@/$label}"; } \
    >"$logs/$slug-$label.prompt.md"
  QWEN_CAPO_BASE=$from UV_SYSTEM_CERTS=1 scripts/qwen-capo.sh "$slug" "@$logs/$slug-$label.prompt.md" \
    >"$logs/$slug-$label.json" 2>>"$logs/$slug.stderr" &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 20
    elapsed=$(( $(date +%s) - start ))
    if (( elapsed > minutes * 60 )); then
      log "[$slug] $label hit the ${minutes}m wall clock; killing it"
      kill_tree "$pid"
    fi
  done
  wait "$pid"; status=$?
  after=$(git rev-parse -q --verify "agent/$slug" || echo none)
  local commits=0
  [[ $after != none && $before != "$after" ]] && commits=$(git rev-list --count "${before/none/$from}..$after")
  local err; err=$(python3 -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get("is_error"))
except Exception: print("no-json")' "$logs/$slug-$label.json")
  log "[$slug] end $label: exit=$status is_error=$err commits=+$commits time=$(( ($(date +%s) - start) / 60 ))m"
  LAST_COMMITS=$commits
  verify_hit "$slug" "$label"
}

time_left() { (( deadline - $(date +%s) > MIN_LEFT * 60 )); }

render_loop() {
  local lane=$1 iter=$2 focus=$3 out="$logs/LOOP-$1-$2.md"
  python3 - "$repo/$dir/prompts/LOOP.md" "$out" "$lane" "$iter" "$focus" <<'EOF'
import sys
src, out, lane, it, focus = sys.argv[1:]
text = open(src).read().replace("{{LANE}}", lane).replace("{{ITER}}", it).replace("{{FOCUS}}", focus)
open(out, "w").write(text)
EOF
  echo "$out"
}

# tasks <slug> <from> <task ids...>
tasks() {
  local slug=$1 from=$2 id; shift 2
  for id in "$@"; do
    time_left || { log "[$slug] out of time before $id"; return; }
    run_hit "$slug" "$from" "$TASK_MIN" "$id" "$repo/$dir/prompts/$id.md"
  done
}

# One loop iteration for a lane; returns 1 when the lane is done (satisfied or dry).
loop_once() {
  local name=$1 slug=$2 from=$3 focus=$4 iter=$5 dry_var=$6
  if git show "agent/$slug:$dir/SATISFIED-$name" >/dev/null 2>&1; then
    log "[$slug] lane $name says it is satisfied"; return 1
  fi
  run_hit "$slug" "$from" "$LOOP_MIN" "loop$iter" "$(render_loop "$name" "$iter" "$focus")"
  if (( LAST_COMMITS == 0 )); then eval "$dry_var=\$(( $dry_var + 1 ))"; else eval "$dry_var=0"; fi
  (( ${!dry_var} >= 3 )) && { log "[$slug] three runs without a commit; lane $name stops"; return 1; }
  return 0
}

morning() {
  local out="$logs/MORNING.md" b
  {
    echo "# Morning — $night"
    echo
    echo "Runner log: \`$runner_log\`. Task replies: \`$replies\`. Night log: \`$dir/NIGHTLOG.md\` on each branch."
    for b in night-eval night-a night-b; do
      git rev-parse -q --verify "agent/$b" >/dev/null || continue
      echo; echo "## agent/$b"; echo
      echo '```'
      git log --oneline "$base..agent/$b"
      echo; git diff --stat "$base..agent/$b" | tail -1
      echo '```'
      echo; echo "Last eval:"
      git show "agent/$b:$dir/NIGHTLOG.md" 2>/dev/null | grep -E '^\*\*Eval|EVAL ' | tail -2
    done
    echo; echo "## Hits"; echo; echo '```'; grep -E 'end |killing|stopping|deadline' "$runner_log"; echo '```'
  } >"$out"
  log "morning summary: $out"
}

push_branches() {
  (( push )) || return
  local b
  for b in night-eval night-a night-b; do
    git rev-parse -q --verify "agent/$b" >/dev/null || continue
    if ! gitleaks git --redact --no-banner --log-opts="$base..agent/$b" "$repo" >>"$runner_log" 2>&1; then
      log "gitleaks flagged agent/$b; not pushing it"; continue
    fi
    ( set +u; source "$repo/.envrc"; export GH_HOST=github.com
      git -c credential.helper= -c 'credential.helper=!gh auth git-credential' \
        push -u origin "agent/$b" ) >>"$runner_log" 2>&1 \
      && log "pushed agent/$b" || log "push of agent/$b failed"
  done
}

main() {
  log "night $night starts; deadline $(date -r "$deadline" '+%a %H:%M')"
  caffeinate -i -m -w $$ &
  preflight
  [[ -z $lanes ]] && run_hit night-eval "$base" 120 J0 "$repo/$dir/prompts/J0.md"
  local from=$base
  git rev-parse -q --verify agent/night-eval >/dev/null && from=agent/night-eval
  local focus_a="Speed and voice: time to first sound, brain latency, turn-taking, how natural he sounds, conversation quality."
  local focus_b="Usefulness through the day: tasks, reminders, the Mac's own apps and data, proactive help, new capabilities."
  if [[ -n $lanes ]]; then
    local lane ids
    for lane in $lanes; do
      IFS=, read -ra ids <<<"${lane#*:}"
      tasks "${lane%%:*}" "$from" "${ids[@]}"
    done
  else
    tasks night-a "$from" J1 J2 J3 J4 J5 J6 J7 J8 J15
    tasks night-b "$from" J9 J10 J11 J12 J13 J14 J16 J17 J18 J22 J23 J19 J20 J21 J24
  fi
  local iter=1 a_on=1 b_on=1 dry_a=0 dry_b=0
  while time_left && (( a_on || b_on )); do
    (( a_on )) && { loop_once A night-a "$from" "$focus_a" "$iter" dry_a || a_on=0; }
    time_left || break
    (( b_on )) && { loop_once B night-b "$from" "$focus_b" "$iter" dry_b || b_on=0; }
    iter=$(( iter + 1 ))
  done
  log "loops done (deadline or both lanes stopped)"
  morning
  push_branches
  log "night $night done"
}

main
