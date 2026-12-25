#!/usr/bin/env bash
#
# Resume an EXISTING project in the containerised workflow.
#
#   docker/resume.sh <project-dir>
#
# It never re-seeds or deletes the project (the state, the git history and
# the evidence ARE the run); resuming only repeats the *launch*, through
# run.sh, preserving the project's recorded image and explicit target access
# supplied through DOCKER_RUN_ARGS.
# Auth is the mounted host ~/.zcode.  The manager session the project
# recorded is continued (`--resume`), so the run keeps its conversation;
# WORKFLOW_SESSION=fresh opens a new one (see docker/run-workflow.sh).
#
# The attempt policy defaults to "do not cut long work":
#   WORKFLOW_ATTEMPT_TIMEOUT=0    no wall-clock cap (the workflow's own default)
#   WORKFLOW_ATTEMPT_PROGRESS=14400   same progress budget as a fresh run
#   WORKFLOW_ATTEMPT_STALL=10800      same liveness budget as a fresh run
# All three can be overridden in the environment.
#
# The image is the one the project recorded at its first launch
# (.zcode-attempts/workflow-image, see run.sh): a resume continues on the
# engine the run started with, however far the workflow has moved.
# WORKFLOW_UPGRADE=1 moves it to the current tree's image instead; a project
# with no record gets the current tree's image (rebuilt when stale).  A container of the same name that is still running is
# refused (two supervisors on one project), unless REPLACE=1.
#
#   DRY_RUN=1            print the resolved launch and exit
#   WORKFLOW_IMAGE       image tag        (default: the recorded one, else from .env)
#   WORKFLOW_CONTAINER   container name   (default: compiler-workflow-zcode-<basename>)
#   WORKFLOW_MAX_STALLS  attempts with no project change before a stop snapshot
#   ZCODE_HOME           host zcode home  (default: ~/zcode-runtimes/<project
#                        name> when it exists, else $HOME/.zcode)
#
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$REPO/docker/lib.sh"

PROJECT="${1:-}"
if [ -z "$PROJECT" ] || [ "$PROJECT" = "-h" ] || [ "$PROJECT" = "--help" ]; then
  sed -n '2,34p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
fi
PROJECT="$(cd "$PROJECT" && pwd)"

[ -f "$PROJECT/docs/compiler-agent/PROJECT_STATE.json" ] || {
  echo "ERROR: no workflow state in $PROJECT (nothing to resume)" >&2; exit 2; }
[ -d "$PROJECT/ops" ] || { echo "ERROR: $PROJECT/ops is missing" >&2; exit 2; }
if [ -z "${ZCODE_HOME:-}" ]; then
  ZCODE_HOME="$HOME/.zcode"
  [ -d "$HOME/zcode-runtimes/$(basename "$PROJECT")" ] \
    && ZCODE_HOME="$HOME/zcode-runtimes/$(basename "$PROJECT")"
fi
workflow_require_zcode_runtime "$ZCODE_HOME"

workflow_read_project_env "$PROJECT"
shown_image="${WORKFLOW_IMAGE:-}"
if [ -z "$shown_image" ] && [ "${WORKFLOW_UPGRADE:-0}" != "1" ] \
   && [ -s "$PROJECT/.zcode-attempts/workflow-image" ]; then
  shown_image="$(head -1 "$PROJECT/.zcode-attempts/workflow-image") (recorded)"
fi
shown_image="${shown_image:-$(workflow_image_tag)}"
export WORKFLOW_CONTAINER="${WORKFLOW_CONTAINER:-$(workflow_container_name "$PROJECT")}"
export WORKFLOW_MAX_STALLS="${WORKFLOW_MAX_STALLS:-3}"
export WORKFLOW_ATTEMPT_TIMEOUT="${WORKFLOW_ATTEMPT_TIMEOUT:-0}"
export WORKFLOW_ATTEMPT_PROGRESS="${WORKFLOW_ATTEMPT_PROGRESS:-14400}"
export WORKFLOW_ATTEMPT_STALL="${WORKFLOW_ATTEMPT_STALL:-10800}"
export SKIP_BUILD="${SKIP_BUILD:-1}"
export DETACH="${DETACH:-1}"
export ZCODE_HOME

echo "resuming $PROJECT"
echo "  image     : $shown_image"
echo "  container : $WORKFLOW_CONTAINER"
echo "  device    : explicit target access via DOCKER_RUN_ARGS"
echo "  c compiler: $([ "$PROJECT_HAS_CC" = "1" ] && echo declared || echo 'none declared')"
echo "  auth      : $ZCODE_HOME (mounted)"
echo "  session   : ${WORKFLOW_RESUME_SESSION:-${WORKFLOW_SESSION:-continue}}"
echo "  attempt   : timeout=${WORKFLOW_ATTEMPT_TIMEOUT} stall=${WORKFLOW_ATTEMPT_STALL} progress=${WORKFLOW_ATTEMPT_PROGRESS} max_stalls=${WORKFLOW_MAX_STALLS}"

if [ "${DRY_RUN:-0}" = "1" ]; then
  echo "DRY_RUN=1: not launching.  It would run:"
  echo "  $REPO/docker/run.sh \"$PROJECT\""
  exit 0
fi

exec "$REPO/docker/run.sh" "$PROJECT"
