#!/usr/bin/env bash
#
# zcode supervisor — the attempt loop for a headless run.  The decision of
# what to run next lives in the workflow (`compiler_agent next-prompt`); this
# script only loops.  Two zcode-specific mechanics:
#
#   1. the attempt runs `zcode -p "<prompt>" --cwd "$PROJECT" --mode yolo
#      --json` with the interactive tools removed (nobody can answer a
#      question or approve a plan in a headless run) and the dynamic workflow
#      mode pinned, recording `.zcode-attempts/attempt-N.{json,err}`;
#   2. project-level hooks (`.zcode/config.json`) run only once the workspace
#      is trusted (`zcode hooks trust grant`); an untrusted one is skipped,
#      which is what the 0.16.9 measurement saw.  The plugin carries the
#      hooks instead, and the status overlay is also PREPENDED to every
#      attempt prompt here (zcode/status_context.py renders it).  Plugin hooks
#      DO fire headless (measured on 0.16.9), and the container entrypoint
#      installs the workflow plugin, so there the overlay arrives twice —
#      redundant, not wrong, and it keeps the state in the prompt if the hook
#      ever fails or the run is started with WORKFLOW_PLUGIN=0.
#
# Attempt budget (no wall-clock cap by default, liveness stall, progress
# rule), the process-group kill, the stop snapshot on a killed attempt,
# provider-failure classification with backoff, reconcile-running at attempt
# boundaries — all read from the engine, never hardcoded here.
#
# Usage:
#   docker/run-workflow.sh [PROJECT_DIR]      # default: the current dir
#
# Environment:
#   COMPILER_WORKFLOW_HOME   workflow home (default: repository root)
#   WORKFLOW_MAX_ATTEMPTS / WORKFLOW_MAX_STALLS
#   WORKFLOW_ATTEMPT_TIMEOUT / WORKFLOW_ATTEMPT_STALL / WORKFLOW_ATTEMPT_PROGRESS
#   WORKFLOW_MODE            zcode permission mode (default yolo — unattended)
#   WORKFLOW_SESSION         continue (default) | always | fresh — whether an
#                            attempt continues the recorded manager session
#                            (`zcode -p ... --resume`); the policy is the
#                            engine's (compiler_agent/supervisor.py
#                            session_policy), the record is
#                            .zcode-attempts/manager-session.json
#   WORKFLOW_RESUME_SESSION  continue this session id (sess_...) instead of the
#                            recorded one
#   WORKFLOW_ZCODE_HEAP_MB   the harness's JS heap ceiling (default 16384; 0
#                            leaves Node's default).  Sub-agents run inside the
#                            manager's process, so its heap grows with every
#                            delegation: at Node's default ~4 GB two runs died
#                            of heap exhaustion (after 30.8h and 9.4h)
#   CHIP / OPS               the two inputs (default chip.md, ops)
#
set -euo pipefail

WF="${COMPILER_WORKFLOW_HOME:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PROJECT="${1:-$PWD}"
PROJECT="$(cd "$PROJECT" && pwd)"
export COMPILER_WORKFLOW_HOME="$WF"
export COMPILER_WORKFLOW_AUTOPILOT=1
export PYTHONPATH="$WF${PYTHONPATH:+:$PYTHONPATH}"
export ZCODE_PROJECT_ROOT="$PROJECT"

CHIP_OVERRIDE_PRESENT="${CHIP+x}"
CHIP="${CHIP:-chip.md}"
OPS="${OPS:-ops}"
# Resolve an existing project's recorded description when no override was given.
if [ -z "${CHIP_OVERRIDE_PRESENT:-}" ] && [ -f "$PROJECT/docs/compiler-agent/PROJECT_STATE.json" ]; then
  CHIP="$(python3 -c 'import sys; from compiler_agent.store import Workspace; print(Workspace(sys.argv[1]).load().inputs.get("chip", "chip.md"))' "$PROJECT")"
fi
REPO="$WF"
. "$WF/docker/lib.sh"
case "$CHIP" in /*) description="$CHIP" ;; *) description="$PROJECT/$CHIP" ;; esac
workflow_require_a100_description "$description"
ZCODE_MODE="${WORKFLOW_MODE:-yolo}"
MAX_ATTEMPTS="${WORKFLOW_MAX_ATTEMPTS:-100}"
MAX_STALLS="${WORKFLOW_MAX_STALLS:-3}"
MAX_PROVIDER_FAILURES="${WORKFLOW_MAX_PROVIDER_FAILURES:-5}"
HEAP_MB="${WORKFLOW_ZCODE_HEAP_MB:-16384}"
if [ "$HEAP_MB" -gt 0 ] 2>/dev/null; then
  export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--max-old-space-size=$HEAP_MB"
fi
SESSION_POLICY="$(python3 -c 'from compiler_agent import supervisor as s; print(s.session_policy())' 2>/dev/null || echo continue)"

read -r ATTEMPT_TIMEOUT ATTEMPT_STALL ATTEMPT_PROGRESS <<EOF
$(python3 -m compiler_agent --root "$PROJECT" --json attempt-budget 2>/dev/null \
  | python3 -c 'import json,sys; b=json.load(sys.stdin); print(b.get("seconds",0), b.get("stall_seconds",10800), b.get("progress_seconds",14400))' 2>/dev/null || echo "0 10800 14400")
EOF
ATTEMPT_TIMEOUT="${WORKFLOW_ATTEMPT_TIMEOUT:-$ATTEMPT_TIMEOUT}"
ATTEMPT_STALL="${WORKFLOW_ATTEMPT_STALL:-$ATTEMPT_STALL}"
ATTEMPT_PROGRESS="${WORKFLOW_ATTEMPT_PROGRESS:-$ATTEMPT_PROGRESS}"

cd "$PROJECT"

# ---- git history for the compiler -------------------------------------------
# Parity with docker/entrypoint.sh: the project keeps its own history, so
# every task/phase is a commit and every gate PASS a tag, and the revision an
# audit or a measurement binds to exists.  Without a repository the engine
# skips all commits silently, and there is nothing to bisect or to fall back
# to.  (The entrypoint does this inside the container; this block covers a
# bare host run of the supervisor.)
if command -v git >/dev/null 2>&1; then
  if [ ! -d .git ]; then
    git init -q && echo "initialised a git repository for the project"
  fi
  # Never commit a generated core dump (a 72 MiB one was once tracked).
  python3 -m compiler_agent --root . ensure-gitignore >/dev/null 2>&1 || true
  if ! git log --oneline -1 >/dev/null 2>&1; then
    git add -A
    git -c user.name=compiler-workflow -c user.email=workflow@localhost \
        commit -q -m "[boot] project inputs" || true
  fi
fi

# -- the project's declared environment (measurement / profiling tools) ------
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

# -- workflow state ---------------------------------------------------------
if [ ! -f docs/compiler-agent/PROJECT_STATE.json ]; then
  echo "initialising workflow state ..."
  python3 -m compiler_agent --root . init --project "$(basename "$PWD")" \
    --chip "$CHIP" --ops "$OPS"
  python3 -m compiler_agent --root . ingest-chip || true
  python3 -m compiler_agent --root . ingest-ops || true
fi

phase() {
  python3 -m compiler_agent --root . --json status 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin).get("phase",""))' 2>/dev/null
}
decision() {   # $@ -> the JSON decision for the next prompt
  python3 -m compiler_agent --root . --json next-prompt "$@"
}
field() {      # $1 json, $2 key
  printf '%s' "$1" | python3 -c "import json,sys; print(json.load(sys.stdin).get('$2',''))"
}
kill_reason() {   # $1 = hard | stall | progress
  local key="reason"
  [ "$1" = "stall" ] && key="stall_reason"
  [ "$1" = "progress" ] && key="progress_reason"
  python3 -m compiler_agent --root "$PROJECT" --json attempt-budget 2>/dev/null \
    | python3 -c "import json,sys; print(json.load(sys.stdin).get('$key',''))" 2>/dev/null
}
# The hook-compensating status overlay (the same text the interactive
# UserPromptSubmit hook injects per turn).  Uses ZCODE_PROJECT_DIR, so it works
# from any cwd.
overlay() {
  ZCODE_PROJECT_DIR="$PROJECT" python3 "$WF/zcode/status_context.py" </dev/null 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin).get("additionalContext",""))' 2>/dev/null
}

echo "compiler-development workflow (zcode supervisor)"
echo "  workflow: $WF"
echo "  project : $PROJECT"
echo "  zcode   : $(zcode --version 2>&1 | head -1)  mode: $ZCODE_MODE  heap: ${HEAP_MB}MB"
echo "  git     : $(git -C "$PROJECT" log --oneline 2>/dev/null | wc -l) commit(s)"

# Liveness is scoped to THIS attempt: the project tree (which the engine
# walks, excluding .git and .zcode-attempts) plus the session files recorded
# below.  A shared zcode home's rollout directory is deliberately NOT globbed
# -- every child of every run on the machine writes there, so a sibling run's
# activity used to keep a stuck attempt alive forever.  The harness keeps only
# the 3 most recent rollout files, though, so a list taken once at launch
# loses the manager's file to pruning and never sees a later sub-agent's.  A
# container mounts its own runtime clone (WORKFLOW_ZCODE_HOME_SHARED=0): every
# file there belongs to this run, so the list is re-taken at every probe.
OWN_SESSIONS=""
own_sessions_captured=0
attempt_started=0
LIVENESS_AGE=0
LIVENESS_ASOF=0
capture_own_sessions() {   # $1 = this attempt's launch epoch
  OWN_SESSIONS="$(find "$HOME/.zcode/cli/rollout" -maxdepth 1 -name '*.jsonl' \
    -newermt "@$1" -printf '%p\n' 2>/dev/null | tr '\n' ' ')"
}
probe_liveness() {   # run the engine probe (a python spawn + a tree walk)
  local args=() f
  if [ "${WORKFLOW_ZCODE_HOME_SHARED:-1}" = 0 ] && [ "$own_sessions_captured" = 1 ]; then
    capture_own_sessions "$attempt_started"
  fi
  if [ "$own_sessions_captured" = 0 ] && [ "$attempt_started" -gt 0 ] \
     && [ $(( $(date +%s) - attempt_started )) -ge 10 ]; then
    # recorded once, shortly after launch: the rollout files that appeared
    # with this attempt are its own manager session (and its early children)
    capture_own_sessions "$attempt_started"
    own_sessions_captured=1
    # a new session is the run's manager from now on (a continued one is
    # already recorded)
    [ -n "$attempt_resume" ] || manager_session record "$attempt_started" >/dev/null
  fi
  for f in $OWN_SESSIONS; do args+=(--session "$f"); done
  LIVENESS_AGE="$(python3 -m compiler_agent --root "$PROJECT" --json liveness \
    "${args[@]}" 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin).get("activity_age_s",0))' 2>/dev/null || echo 0)"
  LIVENESS_ASOF=$(date +%s)
}
activity_age() {   # seconds since this attempt last showed life
  # The probe spawns a python process and walks the tree; the watchdog loop
  # ticks every 5s but the rule fires on the scale of hours, so the probe is
  # throttled to one a minute and the age grows with the clock in between.
  local now
  now=$(date +%s)
  if [ "$LIVENESS_ASOF" = 0 ] || [ $(( now - LIVENESS_ASOF )) -ge 60 ]; then
    probe_liveness
  fi
  local age=$(( LIVENESS_AGE + now - LIVENESS_ASOF ))
  # a resumed session's newest activity predates this attempt; idle time
  # never counts from before the attempt started
  [ "$attempt_started" -gt 0 ] && [ "$age" -gt $(( now - attempt_started )) ] \
    && age=$(( now - attempt_started ))
  echo "$age"
}
# ---- the manager session ----------------------------------------------------
# A restart continues the recorded manager session (WORKFLOW_SESSION=continue):
# the conversation is the run's working memory between commits.  The record
# is read from the harness's session store, not from the attempt's final
# JSON, which a killed attempt never writes.
manager_session() {   # get | record <since-epoch> | set <id>
  python3 "$WF/zcode/manager_session.py" "$1" "$PROJECT" "${@:2}" 2>/dev/null || true
}
RESUME_SESSION=""
if [ -n "${WORKFLOW_RESUME_SESSION:-}" ]; then
  RESUME_SESSION="$(manager_session set "$WORKFLOW_RESUME_SESSION")"
  [ -n "$RESUME_SESSION" ] || echo "WORKFLOW_RESUME_SESSION=$WORKFLOW_RESUME_SESSION is not a manager session of $PROJECT in this zcode home; ignoring it"
elif [ "$SESSION_POLICY" != "fresh" ]; then
  RESUME_SESSION="$(manager_session get)"
fi
last_good_session="$(manager_session get)"
attempt_resume=""
echo "  session : policy=$SESSION_POLICY ${RESUME_SESSION:+continuing $RESUME_SESSION}"

# The attempt counter restarts with the launcher; the previous launcher's
# recordings move aside instead of being overwritten (attempt-1.err of a
# 35-hour attempt once was the only trace of how it ended).
if ls .zcode-attempts/attempt-* >/dev/null 2>&1; then
  prev=".zcode-attempts/prev-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$prev" && mv .zcode-attempts/attempt-* "$prev"/
  echo "  attempts: the previous launcher's recordings -> $prev"
fi

attempt=0
last_rev=""
no_progress=0
provider_failures=0
prev_provider_failed=0
pending_kill_kind=""
while :; do
  # A new attempt means any task left RUNNING belongs to a session that has
  # ended.  Reclaim it so the scheduler re-dispatches the work.
  python3 -m compiler_agent --root . reconcile-running --force \
    --reason "zcode-supervisor attempt $((attempt + 1))" >/dev/null 2>&1 || true
  p="$(phase)"
  if [ "$p" = "DONE" ] || [ "$p" = "BLOCKED" ]; then
    echo "workflow $p after $attempt attempt(s); stopping"
    exit 0
  fi
  attempt=$((attempt + 1))
  if [ "$attempt" -gt "$MAX_ATTEMPTS" ]; then
    echo "workflow reached the attempt cap ($MAX_ATTEMPTS) at phase=$p"
    exit 0
  fi
  rev="$(git -C "$PROJECT" rev-parse HEAD 2>/dev/null || echo none)"
  if [ "$rev" = "$last_rev" ]; then
    if [ "$prev_provider_failed" = "1" ]; then
      echo "the previous attempt died from a provider error before doing work; not counting it as no progress"
    else
      no_progress=$((no_progress + 1))
    fi
  else
    no_progress=0
    last_rev="$rev"
  fi
  if [ "$no_progress" -ge "$MAX_STALLS" ]; then
    echo "no project change across $no_progress attempt(s); writing a stop snapshot"
    python3 -m compiler_agent --root . audit-snapshot \
      --reason "no project change across $no_progress zcode-supervisor attempt(s) at phase=$p" || true
    exit 0
  fi

  args=()
  [ "$attempt" -gt 1 ] && args+=(--after-stop)
  [ -n "${pending_kill_kind:-}" ] && args+=(--timed-out --kill-kind "$pending_kill_kind")
  pending_kill_kind=""
  [ -f KICKOFF.md ] && args+=(--kickoff KICKOFF.md)
  attempt_resume="$RESUME_SESSION"
  [ -n "$attempt_resume" ] && args+=(--resumed)
  d="$(decision "${args[@]}")"
  kind="$(field "$d" kind)"
  prompt="$(field "$d" prompt)"
  # The supervisor may return terminal without the phase changing (a repeated
  # external-blocker adjudication): stop the loop instead of launching an
  # attempt with an empty prompt.
  if [ "$(field "$d" terminal)" = "True" ]; then
    echo "supervisor decision is terminal ($kind); stopping"
    exit 0
  fi
  echo "== attempt $attempt (phase=$p): $kind =="

  # The authoritative state overlay also rides in the prompt itself (same text
  # the plugin hook injects per turn), so it survives a run without the plugin.
  full_prompt="$(overlay)

---

$prompt"

  # Run the attempt in its own process group so a hung tool call (a grandchild)
  # can be killed with it (the watchdog contract: kill the group, not just the
  # child).
  runner=()
  if command -v setsid >/dev/null 2>&1; then runner=(setsid); fi
  mkdir -p "$PROJECT/.zcode-attempts"
  zcode_resume=()
  if [ -n "$attempt_resume" ]; then
    zcode_resume=(--resume "$attempt_resume")
    echo "   continuing manager session $attempt_resume"
  fi
  "${runner[@]}" zcode -p "$full_prompt" "${zcode_resume[@]}" \
    --cwd "$PROJECT" --mode "$ZCODE_MODE" --json \
    --disallowed-tools "AskUserQuestion EnterPlanMode ExitPlanMode" \
    --workflow-mode disabled \
    >"$PROJECT/.zcode-attempts/attempt-$attempt.json" \
    2>"$PROJECT/.zcode-attempts/attempt-$attempt.err" &
  child=$!
  attempt_started=$(date +%s)
  own_sessions_captured=0
  waited=0
  timed_out=0
  kill_kind=""
  progress_rev="$(git -C "$PROJECT" rev-parse HEAD 2>/dev/null || echo none)"
  progress_since=$(( $(date +%s) ))
  while kill -0 "$child" 2>/dev/null; do
    if [ "${ATTEMPT_TIMEOUT:-0}" -gt 0 ] && [ "$waited" -ge "$ATTEMPT_TIMEOUT" ]; then
      kill_kind="hard"
      echo "attempt exceeded ${ATTEMPT_TIMEOUT}s; killing it (no attempt runs unbounded)"
      timed_out=1
      break
    fi
    age="$(activity_age)"
    if [ "${ATTEMPT_STALL:-0}" -gt 0 ] && [ "$age" -ge "$ATTEMPT_STALL" ]; then
      kill_kind="stall"
      echo "no session activity for ${age}s (>= ${ATTEMPT_STALL}s); killing the stuck attempt"
      timed_out=1
      break
    fi
    if [ "${ATTEMPT_PROGRESS:-0}" -gt 0 ]; then
      now_rev="$(git -C "$PROJECT" rev-parse HEAD 2>/dev/null || echo none)"
      if [ "$now_rev" != "$progress_rev" ]; then
        progress_rev="$now_rev"
        progress_since=$(( $(date +%s) ))
      elif [ $(( $(date +%s) - progress_since )) -ge "$ATTEMPT_PROGRESS" ]; then
        kill_kind="progress"
        echo "no project revision change for $(( $(date +%s) - progress_since ))s (>= ${ATTEMPT_PROGRESS}s); killing the churning attempt"
        timed_out=1
        break
      fi
    fi
    sleep 5
    waited=$((waited + 5))
  done
  if [ "$timed_out" = 1 ]; then
    kill -TERM -"$child" 2>/dev/null || kill -TERM "$child" 2>/dev/null || true
    sleep 5
    kill -KILL -"$child" 2>/dev/null || kill -KILL "$child" 2>/dev/null || true
  fi
  rc=0
  wait "$child" 2>/dev/null || rc=$?
  # surface the attempt's answer (the engine commits its own record; this is
  # for the operator following docker logs)
  python3 -c "
import json,sys
try:
    d=json.load(open('$PROJECT/.zcode-attempts/attempt-$attempt.json'))
    print('attempt $attempt settled:', (d.get('response') or '')[:400].replace(chr(10),' '))
except Exception as e:
    sys.stderr.write(f'attempt $attempt produced no JSON ({e}); stderr tail follows\n')
    sys.stderr.write(open('$PROJECT/.zcode-attempts/attempt-$attempt.err').read()[-500:])
" || true
  if [ "$timed_out" = 1 ]; then
    why="$(kill_reason "${kill_kind:-hard}")"
    python3 -m compiler_agent --root . audit-snapshot \
      --reason "${why:-the attempt did not return within its budget}" || true
    pending_kill_kind="${kill_kind:-hard}"
  fi

  # Classify the attempt from what this loop just recorded (the attempt's
  # final JSON + stderr + exit status): a provider error that never produced
  # the attempt's final answer is a transport failure, not a workflow stall.
  # A watchdog kill (137/143, or --timed-out) is infrastructure, never retried
  # as a provider failure.
  outcome_args=(--attempt "$attempt" --exit-code "$rc")
  [ "$timed_out" = 1 ] && outcome_args+=(--timed-out)
  outcome="$(python3 -m compiler_agent --root . --json attempt-outcome \
    "${outcome_args[@]}" 2>/dev/null || echo '{}')"
  if [ "$(field "$outcome" provider_failed)" = "True" ]; then
    prev_provider_failed=1
    # the attempt never got past the provider: whatever session it opened is
    # not the run's manager, so the next attempt continues the last real one
    if [ -n "$last_good_session" ] && [ "$SESSION_POLICY" != "fresh" ]; then
      manager_session set "$last_good_session" >/dev/null
      RESUME_SESSION="$last_good_session"
    fi
    provider_failures=$((provider_failures + 1))
    if [ "$provider_failures" -ge "$MAX_PROVIDER_FAILURES" ]; then
      echo "the provider failed $provider_failures consecutive attempt(s); stopping"
      python3 -m compiler_agent --root . audit-snapshot \
        --reason "provider failure across $provider_failures attempts: $(field "$outcome" error)" || true
      exit 0
    fi
    backoff=$(( provider_failures * 10 ))
    [ "$backoff" -gt 60 ] && backoff=60
    echo "provider error before any work; retrying in ${backoff}s (${provider_failures}/${MAX_PROVIDER_FAILURES})"
    sleep "$backoff"
  else
    prev_provider_failed=0
    provider_failures=0
    last_good_session="$(manager_session get)"
    # inside one launcher an attempt that ended normally is followed by a new
    # session (the hand-off contract), unless WORKFLOW_SESSION=always
    RESUME_SESSION=""
    [ "$SESSION_POLICY" = "always" ] && RESUME_SESSION="$last_good_session"
  fi
  sleep 3
done
