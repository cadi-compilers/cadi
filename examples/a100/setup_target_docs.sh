#!/usr/bin/env bash
# Fetch pinned public SpacemiT K3 CPU & IME v0.6 specification documents into
# $A100_PREFIX/target so new_experiment.py can populate project target/ even
# when the operator corpus does not bundle vendor documentation.
#
#   bash examples/a100/setup_target_docs.sh
#   A100_PREFIX=/opt/a100 bash examples/a100/setup_target_docs.sh
#
# Needs: bash, curl, sha256sum, python3. Safe to rerun (verified files are skipped).
set -euo pipefail

PREFIX="${A100_PREFIX:-$HOME/.local/opt/a100}"
TARGET="$PREFIX/target"
SOURCES="$TARGET/sources"

for tool in curl sha256sum python3; do
  command -v "$tool" >/dev/null || { echo "missing required tool: $tool" >&2; exit 2; }
done

mkdir -p "$SOURCES/images"

CPU_URL="https://raw.githubusercontent.com/spacemit-com/docs-chip/3ea42a6af47f2595428e2870122829dc5e8fc856/en/key_stone/k3/k3_docs/k3_usermanual/08_cpu.md"
CPU_SHA="a8120daa10a1f4aaeabe26b0a1bf599955521f289e66835c5c09b663ac21328e"

IME_URL="https://raw.githubusercontent.com/spacemit-com/docs-ai/2b3894e983a295ed0278bc625867e0c132e0e259/en/architecture/ime_extension.md"
IME_SHA="8085a55c4671a0b90fa9b5e621772fb66a9fc4733d364fd116de617b9fa6da8e"

fetch_pinned() {
  local name="$1" url="$2" sha="$3"
  local dest="$SOURCES/$name"
  if [ -f "$dest" ] && echo "$sha  $dest" | sha256sum -c --status; then
    echo "[$name] $dest verified, skipped"
    return 0
  fi
  echo "[$name] downloading $url"
  curl -fsSL --retry 3 -o "$dest.part" "$url"
  if ! echo "$sha  $dest.part" | sha256sum -c --status; then
    rm -f "$dest.part"
    echo "[$name] SHA-256 mismatch (expected $sha); refusing file" >&2
    exit 1
  fi
  mv "$dest.part" "$dest"
}

fetch_pinned "k3-cpu.md" "$CPU_URL" "$CPU_SHA"
fetch_pinned "ime-v0.6.md" "$IME_URL" "$IME_SHA"

python3 - "$TARGET/SOURCES.json" "$CPU_URL" "$CPU_SHA" "$IME_URL" "$IME_SHA" <<'PY'
import json, sys
from pathlib import Path

out, cpu_url, cpu_sha, ime_url, ime_sha = sys.argv[1:]
payload = {
    "schema": "a100-target-sources/v1",
    "sources": [
        {
            "path": "target/sources/k3-cpu.md",
            "upstream": "spacemit-com/docs-chip",
            "commit": "3ea42a6af47f2595428e2870122829dc5e8fc856",
            "url": cpu_url,
            "sha256": cpu_sha,
        },
        {
            "path": "target/sources/ime-v0.6.md",
            "upstream": "spacemit-com/docs-ai",
            "commit": "2b3894e983a295ed0278bc625867e0c132e0e259",
            "url": ime_url,
            "sha256": ime_sha,
        },
    ],
}
Path(out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY

echo "Done. Target specification pack ready at: $TARGET"
