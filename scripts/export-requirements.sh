#!/usr/bin/env bash
# Regenerate pinned requirements files from uv.lock.
set -euo pipefail
if [[ "${1:-}" == -h || "${1:-}" == --help ]]; then
  cat <<'USAGE'
Regenerate backend/requirements.txt and requirements-dev.txt from uv.lock.
Usage: scripts/export-requirements.sh [-h|--help]
USAGE
  exit 0
fi
cd "$(dirname "$0")/../backend"
uv export --frozen --no-dev --no-emit-project --no-hashes -o requirements.txt >/dev/null
uv export --frozen --only-dev --no-emit-project --no-hashes -o requirements-dev.txt >/dev/null
sed -i '1i -r requirements.txt' requirements-dev.txt
echo "wrote backend/requirements.txt and backend/requirements-dev.txt"
