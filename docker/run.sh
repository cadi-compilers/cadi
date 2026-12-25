#!/usr/bin/env bash
# Run the A100 workflow with a separate compiler project: docker/run.sh PROJECT.
# The project's operator corpus is required; missing chip.md/.env use the A100
# template. Verify the real execution endpoint and core placement independently.
# ZCODE_HOME defaults to the project's own runtime under
# $HOME/zcode-runtimes/<project name>, otherwise $HOME/.zcode.
# WORKFLOW_IMAGE overrides the branch-specific A100 image. SKIP_BUILD=1 reuses
# a matching image; WORKFLOW_ALLOW_STALE_IMAGE=1 explicitly keeps an older image.
# WORKFLOW_UPGRADE=1 updates an image pinned by an earlier project launch.
# DOCKER_RUN_ARGS explicitly adds target access/mounts; none is inferred.
# WORKFLOW_CONTAINER_MEMORY defaults to 8g; choose a host-appropriate limit.
# DETACH=1 runs in the background; REPLACE=1 permits replacing a running container.
# SETUP_ONLY=1 checks and prepares wiring without launching.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$REPO/docker/lib.sh"

PROJECT="${1:-$PWD}"

mkdir -p "$PROJECT"
PROJECT="$(cd "$PROJECT" && pwd)"   # docker -v needs an absolute host path
if [ -z "${ZCODE_HOME:-}" ]; then
  # the project's own runtime, when experiment.sh made one: its sessions (the
  # run's manager session among them) and its model choice live there
  ZCODE_HOME="$HOME/.zcode"
  [ -d "$HOME/zcode-runtimes/$(basename "$PROJECT")" ] \
    && ZCODE_HOME="$HOME/zcode-runtimes/$(basename "$PROJECT")"
fi

# -- the two inputs must exist (seed from the examples when possible) -------
if [ ! -f "$PROJECT/chip.md" ]; then
  if [ -f "$REPO/examples/a100/chip.md" ]; then
    cp "$REPO/examples/a100/chip.md" "$PROJECT/chip.md"
    echo "seeded chip.md from examples/a100/"
  fi
fi
if [ ! -f "$PROJECT/chip.md" ]; then
  echo "ERROR: $PROJECT/chip.md is missing" >&2
  exit 2
fi
if [ ! -d "$PROJECT/ops" ]; then
  echo "ERROR: $PROJECT/ops is missing (the operator corpus is an input)." >&2
  exit 2
fi
workflow_require_a100_description "$PROJECT/chip.md"
if [ ! -f "$PROJECT/.env" ] && [ -f "$REPO/examples/a100/.env" ]; then
  cp "$REPO/examples/a100/.env" "$PROJECT/.env"
  echo "seeded .env from examples/a100/"
fi
# The generated compiler's project instructions: the workflow renders its own
# machine contract into this file between begin/end markers.
if [ ! -f "$PROJECT/AGENTS.md" ] && [ -f "$REPO/docker/AGENTS.compiler.template.md" ]; then
  cp "$REPO/docker/AGENTS.compiler.template.md" "$PROJECT/AGENTS.md"
  echo "seeded AGENTS.md from docker/AGENTS.compiler.template.md"
fi
workflow_require_zcode_runtime "$ZCODE_HOME"
ZCODE_HOME_SHARED=0
if [ "$(realpath "$ZCODE_HOME")" = "$(realpath "$HOME/.zcode" 2>/dev/null || true)" ]; then
  ZCODE_HOME_SHARED=1
  if [ "${WORKFLOW_PLUGIN:-1}" = "1" ]; then
    echo "NOTE: mounting the host's own $ZCODE_HOME: the container installs the workflow"
    echo "      plugin into it, so host zcode sessions load it too.  An isolated run:"
    echo "      docker/runtime-clone.sh <dir> && ZCODE_HOME=<dir> $0 ..."
  fi
fi

# -- image: the project's declared environment picks the flavour ------------
workflow_read_project_env "$PROJECT"
# A project stays on the engine it started with: its first launch records a
# revision-pinned tag of the image it ran, and every later launch (resume.sh,
# a restart after an outage) reuses that image as-is, however far the
# workflow tree has moved since.  WORKFLOW_UPGRADE=1 moves the project to the
# current tree (and records the new image); an explicit WORKFLOW_IMAGE wins.
IMAGE_RECORD="$PROJECT/.zcode-attempts/workflow-image"
if [ -z "${WORKFLOW_IMAGE:-}" ] && [ "${WORKFLOW_UPGRADE:-0}" != "1" ] \
   && [ -s "$IMAGE_RECORD" ]; then
  recorded="$(head -1 "$IMAGE_RECORD")"
  if docker image inspect "$recorded" >/dev/null 2>&1; then
    WORKFLOW_IMAGE="$recorded"
    export WORKFLOW_ALLOW_STALE_IMAGE=1
    echo "image    : the project's own $recorded (recorded at its first launch; WORKFLOW_UPGRADE=1 moves it)"
  else
    echo "NOTE: the project's recorded image $recorded is gone; using the current tree's image."
  fi
fi
IMAGE="${WORKFLOW_IMAGE:-$(workflow_image_tag)}"
workflow_ensure_image "$REPO" "$IMAGE"
if [ ! -s "$IMAGE_RECORD" ] || [ "${WORKFLOW_UPGRADE:-0}" = "1" ]; then
  rev="$(workflow_image_revision "$IMAGE" | tr -c 'A-Za-z0-9_.-' '-' | cut -c1-40)"
  pinned="${IMAGE%%:*}:${IMAGE##*:}-${rev:-unlabelled}"
  [ "$pinned" = "$IMAGE" ] || docker tag "$IMAGE" "$pinned"
  mkdir -p "$(dirname "$IMAGE_RECORD")"
  printf '%s\n' "$pinned" > "$IMAGE_RECORD"
  echo "image    : recorded $pinned as the project's image"
fi

# -- run -------------------------------------------------------------------
# Device mounts follow the project's declared environment; an explicitly set
# DOCKER_RUN_ARGS wins (set it empty to run without them).
if [ -z "${DOCKER_RUN_ARGS+x}" ]; then
  DOCKER_RUN_ARGS="$PROJECT_DEVICE_ARGS"
fi
echo "image    : $IMAGE (revision $(workflow_image_revision "$IMAGE"))"
[ -z "$DOCKER_RUN_ARGS" ] || echo "device   : $DOCKER_RUN_ARGS"

if [ "${DETACH:-0}" = "1" ]; then
  CONTAINER="${WORKFLOW_CONTAINER:-$(workflow_container_name "$PROJECT")}"
  # A detached run leaves its container behind when it exits (no --rm in -d
  # mode); reclaim the name, but never kill a run that is still going.
  workflow_claim_container "$CONTAINER"
  RUN_ARGS=(-d --name "$CONTAINER")
else
  RUN_ARGS=(-i --rm)
fi

docker run "${RUN_ARGS[@]}" \
  --network=host \
  --memory "${WORKFLOW_CONTAINER_MEMORY:-8g}" --memory-swap "${WORKFLOW_CONTAINER_MEMORY:-8g}" \
  --cap-add SYS_ADMIN --cap-add PERFMON --security-opt seccomp=unconfined \
  -e WORKFLOW_UID="$(id -u)" -e WORKFLOW_GID="$(id -g)" \
  -e WORKFLOW_AMBIENT_CAPS="${WORKFLOW_AMBIENT_CAPS-+sys_admin,+perfmon}" \
  -e SETUP_ONLY="${SETUP_ONLY:-0}" \
  -e PROJECT_NAME="$(basename "$PROJECT")" \
  -e WORKFLOW_MODE="${WORKFLOW_MODE:-yolo}" \
  -e ZCODE_MODEL="${ZCODE_MODEL:-}" \
  -e WORKFLOW_PLUGIN="${WORKFLOW_PLUGIN:-1}" \
  -e WORKFLOW_ZCODE_HOME_SHARED="$ZCODE_HOME_SHARED" \
  ${WORKFLOW_STOP_GUARD:+-e WORKFLOW_STOP_GUARD=$WORKFLOW_STOP_GUARD} \
  ${WORKFLOW_ZCODE_HEAP_MB:+-e WORKFLOW_ZCODE_HEAP_MB=$WORKFLOW_ZCODE_HEAP_MB} \
  ${WORKFLOW_SESSION:+-e WORKFLOW_SESSION=$WORKFLOW_SESSION} \
  ${WORKFLOW_RESUME_SESSION:+-e WORKFLOW_RESUME_SESSION=$WORKFLOW_RESUME_SESSION} \
  -e WORKFLOW_MAX_ATTEMPTS="${WORKFLOW_MAX_ATTEMPTS:-100}" \
  -e WORKFLOW_MAX_STALLS="${WORKFLOW_MAX_STALLS:-3}" \
  ${WORKFLOW_ATTEMPT_TIMEOUT:+-e WORKFLOW_ATTEMPT_TIMEOUT=$WORKFLOW_ATTEMPT_TIMEOUT} \
  ${WORKFLOW_ATTEMPT_STALL:+-e WORKFLOW_ATTEMPT_STALL=$WORKFLOW_ATTEMPT_STALL} \
  ${WORKFLOW_ATTEMPT_PROGRESS:+-e WORKFLOW_ATTEMPT_PROGRESS=$WORKFLOW_ATTEMPT_PROGRESS} \
  -e ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}" \
  -e ANTHROPIC_AUTH_TOKEN="${ANTHROPIC_AUTH_TOKEN:-}" \
  -e ANTHROPIC_BASE_URL="${ANTHROPIC_BASE_URL:-}" \
  -e OPENAI_API_KEY="${OPENAI_API_KEY:-}" \
  -v "$PROJECT":/project \
  -v "$ZCODE_HOME":/home/runner/.zcode \
  -v "$REPO/audit-memory":/workflow/audit-memory \
  -v "$REPO/debug-memory":/workflow/debug-memory \
  ${DOCKER_RUN_ARGS:-} \
  "$IMAGE"

if [ "${DETACH:-0}" = "1" ]; then
  echo "started $CONTAINER; follow with:  docker logs -f $CONTAINER"
  echo "the compiler repository is at:   $PROJECT  (git log there for history)"
fi
