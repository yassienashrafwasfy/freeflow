#!/usr/bin/env bash
# Run any command under hard resource caps (memory 3G, CPU 400%, 300s wall).
# Usage: scripts/profile.sh <command...>
set -euo pipefail
if [[ "${1:-}" == -h || "${1:-}" == --help ]]; then
  cat <<'USAGE'
Run any command under hard resource caps (memory 3G, CPU 400%, 300s wall).
Usage: scripts/profile.sh <command...>
Note: sets ulimit -v 8G, which breaks Node/Stryker; see scripts/mutation.sh.
USAGE
  exit 0
fi
(( $# > 0 )) || { echo "usage: $0 <command...>" >&2; exit 2; }
ulimit -v 8388608 2>/dev/null || true   # 8G virtual (Python/numpy reserve a lot); RSS is capped by cgroup
if systemd-run --user --scope -q -p MemoryMax=1M true >/dev/null 2>&1 || systemd-run --user --scope -q true >/dev/null 2>&1; then
  exec nice -n 10 timeout 300 systemd-run --user --scope -q \
    -p MemoryMax=3G -p MemorySwapMax=0 -p CPUQuota=400% "$@"
fi
exec nice -n 10 timeout 300 prlimit --as=4294967296 --cpu=300 "$@"
