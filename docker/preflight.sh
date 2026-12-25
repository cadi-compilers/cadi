#!/usr/bin/env bash
# Read-only control-host preflight: docker/preflight.sh [a100|tests|all].
# Target core placement, IME support and usable memory need target-side probes.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WHAT="${1:-all}"
case "$WHAT" in a100|tests|all) ;; *) echo "expected a100, tests or all" >&2; exit 2 ;; esac
FAILS=0
ok()   { printf '  OK    %s\n' "$*"; }
warn() { printf '  WARN  %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*"; FAILS=$((FAILS + 1)); }
have() { command -v "$1" >/dev/null 2>&1; }
want() { [ "$WHAT" = all ] || [ "$WHAT" = "$1" ]; }
envval() { grep -E "^$1=" "$2" 2>/dev/null | tail -1 | cut -d= -f2-; }
reach() {   # $1 = url; any HTTP answer counts as reachable
  have curl || return 2
  curl -s -o /dev/null -m 8 -w '%{http_code}' "$1" | grep -qv '^000$'
}

echo "== common"
have git && ok "git $(git --version | cut -d' ' -f3)" || fail "git missing"
if have python3; then
  pv="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
  python3 -c 'import sys;sys.exit(sys.version_info < (3, 10))' \
    && ok "python3 $pv" || fail "python3 $pv (tested on 3.10 and 3.11; use >= 3.10)"
else
  fail "python3 missing"
fi
branch="$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null)"
ok "workflow checkout $REPO on ${branch:-?} @ $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null)"
[ -n "$(git config user.name)" ] && [ -n "$(git config user.email)" ] \
  && ok "git identity $(git config user.name)" \
  || warn "git user.name/user.email unset (git config --global ...): commits on the host need it"

if want tests; then
  echo "== tests (python3 -m pytest tests/ -q)"
  python3 -c 'import pytest' 2>/dev/null \
    && ok "pytest $(python3 -c 'import pytest;print(pytest.__version__)')" \
    || warn "pytest missing (pip install pytest); python3 -m tests.test_compiler_agent still runs without it"
  for t in bash tar sha256sum; do have "$t" || fail "$t missing"; done
fi

if want a100; then
  echo "== docker + zcode runtime"
  if ! have docker; then
    fail "docker missing"
  elif ! docker info >/dev/null 2>&1; then
    fail "docker daemon unreachable for $(id -un) (running? in the docker group?)"
  else
    ok "docker $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
  fi
  [ -d "$REPO/debug-memory" ] && ok "debug-memory/ exists" \
    || warn "debug-memory/ missing: mkdir -p $REPO/debug-memory (else docker creates it owned by root)"
  Z="${ZCODE_HOME:-$HOME/.zcode}"
  if [ -x "$Z/server/agents/glm/zcode-agent" ]; then
    ok "zcode runtime $Z (server $(cat "$Z/server/current.json" 2>/dev/null | grep -oE '"[0-9]+\.[0-9]+\.[0-9]+"' | head -1 | tr -d '"'))"
  else
    fail "$Z/server/agents/glm/zcode-agent missing: install zcode and log in, or copy a runtime"
  fi
  [ -f "$Z/v2/credentials.json" ] && ok "zcode credentials present" \
    || fail "$Z/v2/credentials.json missing (not logged in)"
  ls "$Z"/v2/runtime/provider/*/*/endpoint-*/zcode-builtin.json >/dev/null 2>&1 \
    && ok "zcode builtin provider config present" \
    || fail "$Z/v2/runtime/provider/.../zcode-builtin.json missing (start zcode once after login)"
  warn "verify the configured model/provider endpoint and selected image registry; neither is inferred by preflight"
  reach http://deb.debian.org && ok "deb.debian.org reachable (image build apt)" \
    || warn "deb.debian.org not reachable: the image build runs apt-get"
  avail="$(df -BG --output=avail "$HOME" | tail -1 | tr -dc 0-9)"
  [ "${avail:-0}" -ge 60 ] && ok "free disk under \$HOME: ${avail}G" \
    || warn "free disk under \$HOME: ${avail}G (allow for sources, corpus, runtime and compiler artifacts)"
  mem="$(free -g | awk 'NR==2{print $2}')"
  [ "${mem:-0}" -ge 8 ] && ok "RAM ${mem}G" \
    || warn "RAM ${mem}G < the configured container limit: export WORKFLOW_CONTAINER_MEMORY=<less>g"
fi


if want a100; then
  echo "== A100 target readiness"
  [ "$(uname -m)" = riscv64 ] && ok "RISC-V host; identify actual A100 cores before execution" \
    || warn "control host is not the target: configure and verify a target execution endpoint"
  warn "core identities, IME support, shared resources and tool versions are not inferred by preflight"
fi
[ "$FAILS" = 0 ] && echo "preflight: no FAIL (read the WARNs)" || echo "preflight: $FAILS FAIL"
exit "$FAILS"
