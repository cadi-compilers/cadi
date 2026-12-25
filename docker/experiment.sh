#!/usr/bin/env bash
# Prepare a fresh A100 compiler project from target description plus corpus.
# OPS=<corpus directory or archive> docker/experiment.sh [a100] [PROJECT_DIR]
# CHIP and ENV_FILE override the A100 template; KICKOFF_TARGET sets its addendum.
# PREPARE may name a project preparation script; none is required by default.
# PREPARE_ONLY=1 copies inputs without launching. FORCE=1 explicitly permits
# replacing an existing project. ZCODE_HOME selects an isolated logged-in runtime.
# DETACH=0 runs in the foreground. Resume existing projects with resume.sh.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$REPO/docker/lib.sh"

TARGET=a100
case "${1:-}" in
  -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  a100)      shift ;;
  cpu|gpu)   echo "ERROR: this branch supports a100 only" >&2; exit 2 ;;
esac
EXAMPLE="$REPO/examples/$TARGET"
STAMP="$(date +%m%d-%H%M)"
PROJECT="${1:-${PROJECT:-$HOME/compiler-zcode-$TARGET-$STAMP}}"
OPS="${OPS:-}"
CHIP="${CHIP:-$EXAMPLE/chip.md}"
ENV_FILE="${ENV_FILE:-$EXAMPLE/.env}"
KICKOFF="${KICKOFF:-$REPO/docker/KICKOFF_FULL.md}"
KICKOFF_TARGET="${KICKOFF_TARGET-$EXAMPLE/KICKOFF.target.md}"
if [ -z "${PREPARE+set}" ]; then
  PREPARE=""; [ -x "$EXAMPLE/prepare-project.sh" ] && PREPARE="$EXAMPLE/prepare-project.sh"
fi
ZCODE_MODEL="${ZCODE_MODEL-GLM-5.3\$max}"
OWN_RUNTIME=""
if [ -z "${ZCODE_HOME:-}" ]; then
  OWN_RUNTIME="$HOME/zcode-runtimes/$(basename "$PROJECT")"
  ZCODE_HOME="$OWN_RUNTIME"
fi

for f in "$CHIP" "$ENV_FILE" "$KICKOFF" ${KICKOFF_TARGET:+"$KICKOFF_TARGET"}; do
  [ -f "$f" ] || { echo "ERROR: not found: $f" >&2; exit 2; }
done
workflow_require_a100_description "$CHIP"
if [ -z "$OPS" ]; then
  echo "ERROR: OPS is required: the corpus directory, or a release archive whose" >&2
  echo "       top-level directory is the corpus (e.g. OPS=~/Downloads/operator-corpus.tar.gz)." >&2
  exit 2
fi
[ -e "$OPS" ] || { echo "ERROR: corpus not found: $OPS" >&2; exit 2; }
OPS="$(cd "$(dirname "$OPS")" && pwd)/$(basename "$OPS")"
if [ -n "$OWN_RUNTIME" ] && [ ! -e "$OWN_RUNTIME" ]; then
  workflow_require_zcode_runtime "$HOME/.zcode"
else
  workflow_require_zcode_runtime "$ZCODE_HOME"
fi

# The project directory must be fresh (a stale workspace would be resumed),
# but an existing one is somebody's run: never wipe it unasked.
if [ -d "$PROJECT" ] && [ -n "$(ls -A "$PROJECT" 2>/dev/null)" ]; then
  if [ "${FORCE:-0}" != "1" ]; then
    echo "ERROR: $PROJECT already exists and is not empty." >&2
    if [ -f "$PROJECT/docs/compiler-agent/PROJECT_STATE.json" ]; then
      echo "       It holds a workflow run; resume it with: docker/resume.sh $PROJECT" >&2
    fi
    echo "       Pick another PROJECT, or set FORCE=1 to wipe it." >&2
    exit 2
  fi
  rm -rf "$PROJECT"
fi
if [ -n "$OWN_RUNTIME" ] && [ ! -e "$OWN_RUNTIME" ]; then
  ZCODE_HOME="$HOME/.zcode" "$REPO/docker/runtime-clone.sh" "$OWN_RUNTIME" \
    ${ZCODE_MODEL:+--model "$ZCODE_MODEL"} >/dev/null
fi
mkdir -p "$PROJECT/ops"
cp "$CHIP" "$PROJECT/chip.md"
cp "$ENV_FILE" "$PROJECT/.env"
# Bring the chip-declared pack and archive provenance with the target input.
PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}" python3 - "$CHIP" "$PROJECT" <<'PACK'
import shutil, sys
from pathlib import Path
from compiler_agent.engine import _declared_target_pack
from compiler_agent.evidence import resolve
from compiler_agent.target_material import MANIFEST, verify
chip, destination = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
source_root = chip.parent
refs = _declared_target_pack(chip.read_text())
if (source_root / MANIFEST).is_file():
    refs.append(MANIFEST)
for ref in dict.fromkeys(refs):
    source, target = resolve(source_root, ref), resolve(destination, ref)
    if source is None or target is None or not source.exists():
        raise SystemExit(f"invalid or missing declared target material: {ref}")
    if source.is_dir() and any(not child.resolve().is_relative_to(source_root) for child in source.rglob('*')):
        raise SystemExit(f"declared directory escapes source project: {ref}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
    else:
        shutil.copy2(source, target)
verify(destination)
PACK
# Copy the corpus without a nested repository or byte-code caches.
if [ -d "$OPS" ]; then
  corpus_root="$OPS"
  corpus_kind=directory
  corpus_id="$(git -C "$OPS" describe --always --tags --dirty 2>/dev/null || echo untracked)"
else
  unpack="$(mktemp -d)"
  trap 'rm -rf "$unpack"' EXIT
  tar -xf "$OPS" -C "$unpack"
  tops=("$unpack"/*)
  [ "${#tops[@]}" = 1 ] && [ -d "${tops[0]}" ] || {
    echo "ERROR: $OPS must hold exactly one top-level directory (the corpus)" >&2; exit 2; }
  corpus_root="${tops[0]}"
  corpus_kind=archive
  corpus_id="sha256:$(sha256sum "$OPS" | cut -d' ' -f1)"
fi
[ -f "$corpus_root/AGENTS.md" ] || [ -f "$corpus_root/README.md" ] || {
  echo "ERROR: $OPS has no AGENTS.md or README.md at its root: not a corpus root" >&2; exit 2; }
tar -C "$corpus_root" --exclude=.git --exclude=__pycache__ -cf - . | tar -C "$PROJECT/ops" -xf -
python3 - "$PROJECT/CORPUS_SOURCE.json" "$OPS" "$corpus_kind" "$corpus_id" <<'PY'
import json, sys, time
out, source, kind, ident = sys.argv[1:]
json.dump({"source": source, "kind": kind, "id": ident,
           "copied_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
          open(out, "w"), indent=2)
PY
# The kickoff: the canonical order, then the target's addendum.
{ cat "$KICKOFF"; [ -z "$KICKOFF_TARGET" ] || { echo; cat "$KICKOFF_TARGET"; }; } > "$PROJECT/KICKOFF.md"
if [ -n "$PREPARE" ]; then
  echo "preparing the project for $TARGET ($PREPARE)"
  "$PREPARE" "$PROJECT"
fi
workflow_require_a100_description "$PROJECT/chip.md"
workflow_read_project_env "$PROJECT"
echo "experiment ($TARGET)"
echo "  project : $PROJECT"
echo "  chip    : $(head -1 "$PROJECT/chip.md")"
echo "  corpus  : $OPS ($corpus_kind, $corpus_id) -> ops/, $(find "$PROJECT/ops" -type f | wc -l | tr -d ' ') files"
echo "  env     : $(grep -cE '^[A-Z_]+=.' "$PROJECT/.env") declared keys, image $(workflow_image_tag)"
echo "  runtime : $ZCODE_HOME${OWN_RUNTIME:+ (own clone)}, model ${ZCODE_MODEL:-provider default}"
echo "  kickoff : $(head -1 "$PROJECT/KICKOFF.md")${KICKOFF_TARGET:+ + $(basename "$(dirname "$KICKOFF_TARGET")")/$(basename "$KICKOFF_TARGET")}"
if [ "${PREPARE_ONLY:-0}" = "1" ]; then
  echo "PREPARE_ONLY=1: project ready at $PROJECT (not launching)."
  exit 0
fi

export DETACH="${DETACH:-1}" ZCODE_HOME ZCODE_MODEL
"$REPO/docker/run.sh" "$PROJECT"

if [ "$DETACH" = "1" ]; then
  echo
  echo "state:  python3 -c \"import json;d=json.load(open('$PROJECT/docs/compiler-agent/PROJECT_STATE.json'));print(d['phase'],{k:v for k,v in d['gates'].items() if v=='PASS'})\""
  echo "resume: docker/resume.sh $PROJECT"
fi
