#!/usr/bin/env bash
#
# Create an ISOLATED copy of the zcode runtime for an experiment container.
#
#   docker/runtime-clone.sh [DEST] [--model MODEL_ID]
#     e.g. docker/runtime-clone.sh ~/runtimes/exp1 --model GLM-5.3-Flash
#   --model writes v2/provider_config_model.json with defaultModelSelection
#   (the headless model-selection channel: pass ZCODE_MODEL to the launchers,
#   the entrypoint exports ZCODE_PERSONAL_PROVIDER_CONFIG_FILE at it).
#
# Why: the default launch mounts the host's whole ~/.zcode, which is shared
# mutable state (OAuth refresh tokens, the session sqlite, rollout logs) and
# also contains every past session's records — a clean-room concern.  An
# experiment should mount a clone instead:
#
#   docker/runtime-clone.sh ~/zcode-runtimes/exp1
#   ZCODE_HOME=~/zcode-runtimes/exp1 docker/run.sh <project>
#
# The clone carries exactly what a headless run needs:
#   server/                  the self-contained runtime (wrapper + node + bundle)
#   v2/runtime/              the builtin provider configs (resolved per version)
#   v2/credentials.json      the login (OAuth) — login once on the host first
#   v2/provider_config.json  the personal provider overrides
#   v2/setting.json          host settings
# and deliberately EXCLUDES the mutable/desktop surfaces:
#   cli/  (sessions db, rollout logs of past runs, exec, artifacts)
#   v2/tasks-index*, telemetry, certs cache
# so parallel experiments never contend on one sqlite and never see each
# other's (or the desktop's) history.  Without cli/ a clone has no plugins:
# the container entrypoint installs the workflow plugin into it from the
# image, which is why each run needs its own clone (one shared home means
# one shared plugin cache, and the last run to start owns everyone's hooks).  A clone is a point-in-time copy:
# re-run this script to pick up a host runtime update.
#
set -euo pipefail

SRC="${ZCODE_HOME:-$HOME/.zcode}"
DEST="${1:-$HOME/zcode-runtimes/$(date +%m%d-%H%M)}"
MODEL=""
if [ "${2:-}" = "--model" ] && [ -n "${3:-}" ]; then MODEL="$3"; fi

[ -x "$SRC/server/agents/glm/zcode-agent" ] || {
  echo "ERROR: $SRC is not a usable zcode runtime (log in once: zcode login)" >&2
  exit 2
}
[ -e "$DEST" ] && { echo "ERROR: $DEST already exists (refusing to overwrite)" >&2; exit 2; }

mkdir -p "$DEST"
echo "cloning $SRC -> $DEST"
cp -a "$SRC/server" "$DEST/server"

mkdir -p "$DEST/v2"
for f in credentials.json provider_config.json setting.json; do
  [ -f "$SRC/v2/$f" ] && cp -a "$SRC/v2/$f" "$DEST/v2/$f"
done
[ -d "$SRC/v2/runtime" ] && cp -a "$SRC/v2/runtime" "$DEST/v2/runtime"

if [ -n "$MODEL" ]; then
  python3 "$(dirname "${BASH_SOURCE[0]}")/model_selection.py" \
    "$DEST/v2/provider_config.json" "$DEST/v2/provider_config_model.json" "$MODEL"
  echo "  model : $MODEL (v2/provider_config_model.json; launch with ZCODE_MODEL=$MODEL)"
fi
du -sh "$DEST" | sed 's/^/  size: /'
echo "use it with:"
echo "  ZCODE_HOME=$DEST docker/run.sh <project>        # or experiment.sh / resume.sh"
echo "(run.sh picks the image flavour and the device mounts from the project's .env,"
echo " and rebuilds a reused image built from another workflow revision)"
