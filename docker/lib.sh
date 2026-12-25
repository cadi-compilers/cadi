# A100 branch launcher helpers. The control host may differ from the target.
# No other-target device mounts or compiler restrictions are inferred from .env.
workflow_read_project_env() {
  local env_file="$1/.env"
  PROJECT_IMAGE_FLAVOR=a100
  PROJECT_DEVICE_ARGS=""
  PROJECT_HAS_CC=0
  if [ -f "$env_file" ] && grep -qE '^(CC|CXX)=[^[:space:]]' "$env_file"; then
    PROJECT_HAS_CC=1
  fi
}

workflow_image_tag() {
  local branch
  branch="$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo detached)"
  [ "$branch" = HEAD ] && branch=detached
  branch="$(printf '%s' "$branch" | tr -c 'A-Za-z0-9_.-' '-' | cut -c1-120)"
  echo "compiler-workflow-a100:$branch"
}

# Check source descriptions before preparation can replace a project or clone
# a runtime; PREPARE_ONLY must obey the same scope as a direct launch.
workflow_require_a100_description() {
  PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}" python3 - "$1" <<'SCOPE'
import re, sys
from pathlib import Path
from compiler_agent.knowledge import _PROFILE_LINE
text = Path(sys.argv[1]).read_text()
profile = _PROFILE_LINE.search(text)
if not profile or profile[1].lower() != "k3-a100" or not re.search(
        r"(?mi)^Required execution evidence:\s*resources\s*$", text):
    raise SystemExit("ERROR: this branch requires the k3-a100 profile and Required execution evidence: resources; use the A100 template")
SCOPE
}

# -- the zcode runtime --------------------------------------------------------
workflow_require_zcode_runtime() {   # $1 = the host zcode home
  [ -x "$1/server/agents/glm/zcode-agent" ] && return 0
  echo "ERROR: $1 is not a usable zcode runtime" >&2
  echo "       (needs server/agents/glm/zcode-agent; log in once on the host: zcode login)." >&2
  exit 2
}

# -- the image ----------------------------------------------------------------
# The workflow is baked into the image (COPY . /workflow), so an image built
# from an older tree silently runs old engine and skills — a real run was lost
# to exactly that.  Every image is labelled with the revision of the tree it
# was built from, and a reused image whose label differs is rebuilt.
#
# The revision is the commit plus, for a dirty tree, a digest of the
# uncommitted changes and untracked files.  Paths that are bind-mounted over
# their baked copies at run time (or never baked) are left out, so audit
# writes during a run do not make every image "stale".
WORKFLOW_REVISION_LABEL=org.opencontainers.image.revision
WORKFLOW_REVISION_PATHSPEC=(. ':(exclude)audit-memory' ':(exclude)debug-memory'
                            ':(exclude)docs/compiler-agent')

workflow_context_revision() {   # $1 = the workflow repository
  local repo="$1" head changes
  head="$(git -C "$repo" rev-parse --short=12 HEAD 2>/dev/null)" || { echo unknown; return; }
  changes="$( { git -C "$repo" diff HEAD -- "${WORKFLOW_REVISION_PATHSPEC[@]}"
                git -C "$repo" ls-files -z --others --exclude-standard \
                    -- "${WORKFLOW_REVISION_PATHSPEC[@]}" \
                  | (cd "$repo" && xargs -0 -r sha256sum)
              } 2>/dev/null)"
  if [ -z "$changes" ]; then
    echo "$head"
  else
    echo "$head-dirty-$(printf '%s' "$changes" | sha256sum | cut -c1-12)"
  fi
}

workflow_image_revision() {   # $1 = image tag; empty when absent or unlabelled
  docker image inspect --format "{{index .Config.Labels \"$WORKFLOW_REVISION_LABEL\"}}" \
    "$1" 2>/dev/null | sed 's/^<no value>$//'
}

workflow_build_image() {   # $1 = the workflow repository, $2 = image tag
  local repo="$1" image="$2" base with_cc
  base="debian:bookworm-slim"; with_cc=1
  base="${WORKFLOW_BASE_IMAGE:-$base}"
  with_cc="${WORKFLOW_WITH_CC:-$with_cc}"
  echo "building $image (base=$base WITH_CC=$with_cc) ..."
  docker build \
    --build-arg "BASE_IMAGE=$base" \
    --build-arg "WITH_CC=$with_cc" \
    --build-arg "WORKFLOW_REVISION=$(workflow_context_revision "$repo")" \
    -f "$repo/docker/Dockerfile" -t "$image" "$repo"
}

# Build, reuse or refuse, per SKIP_BUILD / WORKFLOW_ALLOW_STALE_IMAGE.
workflow_ensure_image() {   # $1 = the workflow repository, $2 = image tag
  local repo="$1" image="$2" built want
  if [ "${SKIP_BUILD:-0}" != "1" ]; then
    workflow_build_image "$repo" "$image"
    return
  fi
  if ! docker image inspect "$image" >/dev/null 2>&1; then
    if [ "${WORKFLOW_ALLOW_STALE_IMAGE:-0}" = "1" ]; then
      # An explicit pin must never fall through to a registry pull.
      echo "ERROR: $image is not built locally (docker run would try to pull it)." >&2
      exit 2
    fi
    echo "$image is not built locally — building it."
    workflow_build_image "$repo" "$image"
    return
  fi
  if [ "${WORKFLOW_ALLOW_STALE_IMAGE:-0}" = "1" ]; then
    echo "NOTE: WORKFLOW_ALLOW_STALE_IMAGE=1 — reusing $image as-is (revision $(workflow_image_revision "$image"))."
    return
  fi
  built="$(workflow_image_revision "$image")"
  want="$(workflow_context_revision "$repo")"
  if [ "$want" = unknown ] || [ "$built" != "$want" ]; then
    echo "WARNING: $image was built from ${built:-an unlabelled tree}, the workflow is at $want —"
    echo "         rebuilding, so the run uses the current engine and skills."
    echo "         (WORKFLOW_ALLOW_STALE_IMAGE=1 keeps the old image.)"
    workflow_build_image "$repo" "$image"
  fi
}

# -- the container ------------------------------------------------------------
# One container per project, named after the project's basename (docker
# refuses path-shaped names), so a resume finds the run an experiment started.
workflow_container_name() {   # $1 = project dir
  local suffix="${1##*/compiler-}"
  [ "$suffix" = "$1" ] && suffix="$(basename "$1")"
  suffix="$(printf '%s' "$suffix" | tr -c 'a-zA-Z0-9_.-' '-')"
  echo "compiler-workflow-zcode-$suffix"
}

# Reclaim a finished container's name; refuse to kill a running one (it is
# somebody's run) unless REPLACE=1.
workflow_claim_container() {   # $1 = container name
  local running
  running="$(docker container inspect --format '{{.State.Running}}' "$1" 2>/dev/null)" || return 0
  if [ "$running" = "true" ] && [ "${REPLACE:-0}" != "1" ]; then
    echo "ERROR: container $1 is running (docker logs -f $1)." >&2
    echo "       Stop it first, pick another WORKFLOW_CONTAINER, or set REPLACE=1 to kill it." >&2
    exit 2
  fi
  docker rm -f "$1" >/dev/null
}
