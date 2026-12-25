#!/usr/bin/env bash
#
# zcode in-container entrypoint.
#
#   /workflow      the workflow home (baked into the image)
#   /project       the compiler repository (mounted, own git history)
#   /home/runner/.zcode   the zcode runtime + credentials (mounted from the
#                         host's ~/.zcode by docker/run.sh)
#
# It drops root (keeping the profiling ambient caps), verifies the zcode
# runtime, seeds the project's zcode workspace wiring, initialises the
# workflow state if needed, and then delegates to the supervisor
# (docker/run-workflow.sh).
#
set -euo pipefail

# -- drop root, keeping the profiling capabilities as ambient caps -----------
# run.sh grants SYS_ADMIN/PERFMON so a real profiler can read hardware
# counters, but docker hands them only to uid 0.  Drop to the invoking uid
# with the caps raised as ambient.
if [ "$(id -u)" = "0" ] && [ -n "${WORKFLOW_UID:-}" ] && [ "${WORKFLOW_UID}" != "0" ]; then
  uid="${WORKFLOW_UID}"; gid="${WORKFLOW_GID:-$WORKFLOW_UID}"
  caps="${WORKFLOW_AMBIENT_CAPS-+sys_admin,+perfmon}"
  base=(--reuid="$uid" --regid="$gid" --clear-groups)
  if [ -n "$caps" ] && setpriv "${base[@]}" --inh-caps "$caps" --ambient-caps "$caps" \
      -- true 2>/dev/null; then
    exec setpriv "${base[@]}" --inh-caps "$caps" --ambient-caps "$caps" \
      -- env HOME=/home/runner bash "$0" "$@"
  fi
  if [ -n "$caps" ]; then
    echo "warning: ambient caps '$caps' unavailable; running unprivileged" \
         "(a hardware-counter profiler will report no permission)" >&2
  fi
  exec setpriv "${base[@]}" -- env HOME=/home/runner bash "$0" "$@"
fi

WORKFLOW_HOME=/workflow
PROJECT=/project
export COMPILER_WORKFLOW_HOME="$WORKFLOW_HOME"
export ZCODE_PROJECT_ROOT="$PROJECT"

PROJECT_NAME="${PROJECT_NAME:-$(basename "$PROJECT")}"
CHIP="${CHIP:-chip.md}"
OPS="${OPS:-ops}"

# -- the zcode runtime must be mounted --------------------------------------
# The desktop app passes the provider config location via env; a standalone
# container invocation must derive it from the mounted runtime (the version
# directory changes with app updates, so resolve it, never hardcode).
if [ -z "${ZCODE_BUILTIN_PROVIDER_CONFIG_FILE:-}" ]; then
  builtin="$(ls -t "$HOME"/.zcode/v2/runtime/provider/*/*/endpoint-*/zcode-builtin.json 2>/dev/null | head -1 || true)"
  if [ -n "$builtin" ]; then
    export ZCODE_BUILTIN_PROVIDER_CONFIG_FILE="$builtin"
  fi
fi
if [ -z "${ZCODE_PERSONAL_PROVIDER_CONFIG_FILE:-}" ] \
    && [ -f "$HOME/.zcode/v2/provider_config.json" ]; then
  export ZCODE_PERSONAL_PROVIDER_CONFIG_FILE="$HOME/.zcode/v2/provider_config.json"
fi
# Headless model selection (the verified channel): a side personal config the
# env var points at (docker/model_selection.py says why not the default file).
# A runtime that already carries a side config (runtime-clone.sh --model, or
# an earlier ZCODE_MODEL launch) keeps using it, so a resume without
# ZCODE_MODEL does not fall back to the provider's default model.
SIDE="$HOME/.zcode/v2/provider_config_model.json"
if [ -n "${ZCODE_MODEL:-}" ]; then
  python3 "$WORKFLOW_HOME/docker/model_selection.py" \
    "$HOME/.zcode/v2/provider_config.json" "$SIDE" "$ZCODE_MODEL"
  export ZCODE_PERSONAL_PROVIDER_CONFIG_FILE="$SIDE"
  echo "zcode model selection: $ZCODE_MODEL (side config; the default file is provisioning-rewritten)"
elif [ -f "$SIDE" ]; then
  export ZCODE_PERSONAL_PROVIDER_CONFIG_FILE="$SIDE"
  echo "zcode model selection: the runtime's side config ($(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); s=(d.get("config") or {}).get("defaultModelSelection") or d.get("defaultModelSelection") or {}; print(s.get("modelId"), (s.get("options") or {}).get("reasoningLevel", ""))' "$SIDE" 2>/dev/null))"
fi
if ! zcode --version >/dev/null 2>&1; then
  echo "ERROR: the zcode runtime is not usable in this container." >&2
  echo "       docker/run.sh mounts the host's ~/.zcode at /home/runner/.zcode" >&2
  echo "       (server + v2 credentials).  Check the mount and that the host has" >&2
  echo "       logged in (zcode login on the host once)." >&2
  exit 3
fi

# -- the workflow's own plugin ----------------------------------------------
# zcode runs a project-level hook only once the workspace is trusted
# (`zcode hooks trust grant`; an untrusted one is skipped), so the spawn
# guard, the stop guard and the per-turn status overlay come from an
# installed plugin, which needs no per-project trust — and zcode runs a
# plugin from its cached copy.  Installing from /workflow on
# every start makes the guards the ones of the engine this run uses;
# install_plugin.sh proves the cache matches /workflow file by file.  A failed
# install stops the run: a run without its guards is not the run it claims to
# be.  WORKFLOW_PLUGIN=0 runs without the plugin (workspace wiring only).
PLUGIN_ACTIVE=0
if [ "${WORKFLOW_PLUGIN:-1}" = "1" ]; then
  if [ "${WORKFLOW_ZCODE_HOME_SHARED:-0}" = "1" ]; then
    echo "warning: the mounted zcode home is the host's own: the plugin installed here is" >&2
    echo "         the host's too, and parallel runs from different workflow revisions" >&2
    echo "         overwrite each other's hooks.  Use docker/runtime-clone.sh per run." >&2
  fi
  if ! bash "$WORKFLOW_HOME/docker/install_plugin.sh" "$WORKFLOW_HOME"; then
    echo "ERROR: could not install the workflow plugin from $WORKFLOW_HOME." >&2
    echo "       (WORKFLOW_PLUGIN=0 runs without the spawn/stop guards.)" >&2
    exit 4
  fi
  PLUGIN_ACTIVE=1
fi

cd "$PROJECT"

# -- git history for the compiler ------------------------------------------
git config --global --add safe.directory '*' >/dev/null 2>&1 || true
if [ ! -d .git ]; then
  git init -q
fi
if [ ! -f .gitignore ]; then
  cat > .gitignore <<'EOF'
__pycache__/
*.pyc
.pytest_cache/
.home/
.zcode/
.zcode-attempts/
*.o
*.so
build/
callgrind.out*
EOF
fi
( cd "$WORKFLOW_HOME" && python3 -m compiler_agent --root "$PROJECT" \
    ensure-gitignore ) || true
# Only the very first commit is "project inputs".  On a resume the tree may
# hold a killed attempt's uncommitted work, which must not be recorded under
# that name; the engine commits it with the task it belongs to.
if ! git log --oneline -1 >/dev/null 2>&1; then
  git add -A
  git -c user.name=compiler-workflow -c user.email=workflow@localhost \
      commit -q -m "[boot] project inputs" || true
fi

# -- the project's zcode workspace wiring -----------------------------------
# With the plugin active it provides the MCP server, skills and commands, so
# the workspace copies this entrypoint seeded earlier are removed (otherwise
# every tool and skill is loaded twice).  Only what is recognisably ours goes:
# the MCP server entry that runs /workflow's server (the file goes with it
# when nothing else is left; an untrusted project-level hooks block is
# skipped by zcode anyway), and links into /workflow.
if [ "$PLUGIN_ACTIVE" = "1" ]; then
  [ -f .zcode/config.json ] && python3 - <<'PYEOF' || true
import json, os
path = ".zcode/config.json"
cfg = json.load(open(path))
servers = cfg.get("mcp", {}).get("servers", {})
if servers.get("workflow", {}).get("args") == ["/workflow/zcode/mcp_workflow_server.py"]:
    del servers["workflow"]
    if not servers:
        cfg["mcp"].pop("servers")
    if not cfg["mcp"]:
        cfg.pop("mcp")
    if not set(cfg) - {"hooks"}:
        os.remove(path)
    else:
        json.dump(cfg, open(path, "w"), indent=2)
PYEOF
  for l in .zcode/commands .zcode/skills/*; do
    [ -L "$l" ] && case "$(readlink "$l")" in /workflow/*) rm -f "$l" ;; esac
  done
  rmdir .zcode/skills .zcode 2>/dev/null || true
fi

# Without the plugin, the workspace is the only way the MCP server and skills
# reach the session.  Config-file MCP does not expand variables, so the server
# path is ABSOLUTE (/workflow is baked into the image).  The supervisor
# prepends the status overlay (zcode/status_context.py) to every attempt
# prompt either way.
if [ "$PLUGIN_ACTIVE" = "0" ] && [ ! -f .zcode/config.json ]; then
  mkdir -p .zcode
  cat > .zcode/config.json <<'EOF'
{
  "mcp": {
    "servers": {
      "workflow": {
        "type": "stdio",
        "command": "python3",
        "args": ["/workflow/zcode/mcp_workflow_server.py"]
      }
    }
  }
}
EOF
fi
# Commands and skills are links into the baked workflow, refreshed on every
# start: a resumed project must see the skills of the image it now runs on,
# including ones added since the project began.  A real directory the
# project put there itself is left alone.
link_into() {   # $1 = target, $2 = link
  if [ -d "$2" ] && [ ! -L "$2" ]; then return 0; fi
  ln -sfn "$1" "$2"
}
if [ "$PLUGIN_ACTIVE" = "0" ]; then
  mkdir -p .zcode/skills
  link_into /workflow/.zcode/commands .zcode/commands
  find .zcode/skills -maxdepth 1 -type l ! -exec test -e {} \; -delete
  for s in "$WORKFLOW_HOME"/skills/*/; do
    link_into "$s" ".zcode/skills/$(basename "$s")"
  done
fi

# -- workflow state ---------------------------------------------------------
if [ ! -f docs/compiler-agent/PROJECT_STATE.json ]; then
  ( cd "$WORKFLOW_HOME" && python3 -m compiler_agent --root "$PROJECT" \
      init --project "$PROJECT_NAME" --chip "$CHIP" --ops "$OPS" )
  ( cd "$WORKFLOW_HOME" && python3 -m compiler_agent --root "$PROJECT" \
      ingest-chip ) || true
  ( cd "$WORKFLOW_HOME" && python3 -m compiler_agent --root "$PROJECT" \
      ingest-ops ) || true
fi

if [ "${SETUP_ONLY:-0}" = "1" ]; then
  echo "setup complete:"
  echo "  workflow home : $WORKFLOW_HOME"
  echo "  project root  : $PROJECT"
  echo "  zcode         : $(zcode --version 2>&1 | head -1)"
  echo "  git log       : $(git log --oneline 2>/dev/null | wc -l) commit(s)"
  echo "  phase         : $(cd "$WORKFLOW_HOME" && python3 -m compiler_agent --root "$PROJECT" --json status | python3 -c 'import json,sys; print(json.load(sys.stdin)["phase"])')"
  exit 0
fi

# -- autonomous run ---------------------------------------------------------
# The supervision policy lives in the workflow (next-prompt), the loop itself
# is docker/run-workflow.sh.  WORKFLOW_MODE maps to the zcode
# permission mode (headless defaults to yolo — unattended, no prompts).
export WORKFLOW_MODE="${WORKFLOW_MODE:-yolo}"
exec bash "$WORKFLOW_HOME/docker/run-workflow.sh" "$PROJECT"
