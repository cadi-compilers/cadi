#!/usr/bin/env bash
#
# Install the workflow's own zcode plugin into the zcode home ($HOME/.zcode)
# from a workflow tree, and prove the installed copy IS that tree.
#
#   docker/install_plugin.sh [WORKFLOW_HOME]     # default $COMPILER_WORKFLOW_HOME
#
# zcode skips project-level hooks until the workspace is trusted (`zcode
# hooks trust grant`), so the spawn guard, the stop guard and the status
# overlay come from an installed plugin instead, and zcode runs the
# plugin from its own cached copy (cli/plugins/cache/...), not from the tree
# it was installed from.  So the entrypoint installs from /workflow on every
# start, and this script checks the cache file by file against the tree —
# zcode's own messages are not evidence (measured on 0.16.9: a reinstall at
# the same version keeps the old cache, `plugins update` resyncs it while
# printing "already up to date").
#
# The marketplace is removed first because the name may be registered from
# another source (a host checkout); the cached plugin survives that.
set -euo pipefail

WF="${1:-${COMPILER_WORKFLOW_HOME:?COMPILER_WORKFLOW_HOME is not set}}"
NAME=compiler-workflow
ID="$NAME@$NAME"

zcode plugins marketplace remove "$NAME" >/dev/null 2>&1 || true
zcode plugins marketplace add "$WF" >/dev/null
zcode plugins install "$ID" >/dev/null
zcode plugins update "$ID" >/dev/null

python3 - "$HOME/.zcode/cli/plugins/installed_plugins.json" "$ID" "$WF" <<'PYEOF'
import hashlib, json, os, sys

index, plugin_id, tree = sys.argv[1:]
entry = next((p for p in json.load(open(index)).get("plugins", [])
              if p.get("id") == plugin_id), None)
if entry is None:
    sys.exit(f"{plugin_id} is not in {index} after the install")
installed = entry["installPath"]

# What zcode loads from the plugin: manifest, hooks and their scripts, the MCP
# server, skills, commands, agents.  The engine itself is not here: hooks and
# the server import it from COMPILER_WORKFLOW_HOME.
PARTS = (".zcode-plugin", "zcode", "skills", "agents", ".zcode/commands")

def digests(root):
    out = {}
    for part in PARTS:
        base = os.path.join(root, part)
        for d, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                if f.endswith(".pyc"):
                    continue
                p = os.path.join(d, f)
                with open(p, "rb") as fh:
                    out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out

want, have = digests(tree), digests(installed)
diff = sorted(k for k in want.keys() | have.keys() if want.get(k) != have.get(k))
if diff:
    sys.exit(f"the installed {plugin_id} differs from {tree} in {len(diff)} file(s): "
             + ", ".join(diff[:5]))
print(f"{plugin_id} {entry.get('version')} installed from {tree}: "
      f"{len(want)} plugin files identical ({installed})")
PYEOF
