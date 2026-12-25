#!/usr/bin/env bash
# Install the pinned K3 A100 toolchain, QEMU and LLVM into $A100_PREFIX.
#
#   bash examples/a100/setup_toolchain.sh            # installs into ~/.local/opt/a100
#   A100_PREFIX=/opt/a100 bash examples/a100/setup_toolchain.sh
#
# Every asset is a public GitHub release named in
# examples/a100/new-experiment/template/a100_support/lock.json (repository,
# tag, filename, SHA-256, install directory). A download whose digest does not
# match is refused. An asset whose directory already exists is skipped, so the
# script is safe to rerun. Needs: bash, curl, tar (with xz), python3, sha256sum.
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOCK="${A100_LOCK:-$HERE/new-experiment/template/a100_support/lock.json}"
PREFIX="${A100_PREFIX:-$HOME/.local/opt/a100}"
DOWNLOADS="${A100_DOWNLOADS:-$PREFIX/downloads}"

for tool in curl tar python3 sha256sum; do
  command -v "$tool" >/dev/null || { echo "missing required tool: $tool" >&2; exit 2; }
done
[ -f "$LOCK" ] || { echo "lock file not found: $LOCK" >&2; exit 2; }
mkdir -p "$PREFIX" "$DOWNLOADS"

# name repository tag filename sha256 directory, one asset per line
python3 - "$LOCK" > "$DOWNLOADS/.assets" <<'PY'
import json, sys
lock = json.load(open(sys.argv[1]))
for name, a in lock["assets"].items():
    print(name, a["repository"], a["tag"], a["filename"], a["sha256"], a["directory"])
PY

while read -r name repo tag file sha dir; do
  target="$PREFIX/$dir"
  if [ -d "$target" ]; then
    echo "[$name] $target exists, skipped"
    continue
  fi
  archive="$DOWNLOADS/$file"
  if [ ! -f "$archive" ] || ! echo "$sha  $archive" | sha256sum -c --status; then
    url="https://github.com/$repo/releases/download/$tag/$file"
    echo "[$name] downloading $url"
    curl -fL --retry 3 -o "$archive.part" "$url"
    mv "$archive.part" "$archive"
  fi
  if ! echo "$sha  $archive" | sha256sum -c --status; then
    echo "[$name] SHA-256 mismatch for $archive (expected $sha); refusing it" >&2
    exit 1
  fi
  echo "[$name] unpacking into $target"
  staging="$(mktemp -d "$PREFIX/.unpack-$name.XXXXXX")"
  tar -xf "$archive" -C "$staging"
  # An archive with one top-level directory becomes $target; otherwise its
  # contents do.
  entries=("$staging"/*)
  if [ "${#entries[@]}" -eq 1 ] && [ -d "${entries[0]}" ]; then
    mv "${entries[0]}" "$target"
    rmdir "$staging"
  else
    mv "$staging" "$target"
  fi
done < "$DOWNLOADS/.assets"

echo
echo "Checking the installed tools:"
"$PREFIX/toolchain-1.1.2/bin/riscv64-unknown-linux-gnu-gcc" --version | head -1
"$PREFIX/jdsk-qemu-10.0.2/bin/qemu-riscv64" --version | head -1
test -d "$PREFIX/toolchain-1.1.2/sysroot" && echo "sysroot: $PREFIX/toolchain-1.1.2/sysroot"
echo
echo "Done. Next steps:"
echo "  bash examples/a100/setup_target_docs.sh"
echo "  python3 -m venv .venv && source .venv/bin/activate"
echo "  python3 -m pip install -r examples/a100/requirements-corpus.txt"
