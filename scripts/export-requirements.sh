#!/usr/bin/env bash
# Regenerate pinned requirements files from uv.lock.
set -euo pipefail
cd "$(dirname "$0")/../backend"
uv export --frozen --no-dev --no-emit-project --no-hashes -o requirements.txt >/dev/null
uv export --frozen --only-dev --no-emit-project --no-hashes -o requirements-dev.txt >/dev/null
sed -i '1i -r requirements.txt' requirements-dev.txt
echo "wrote backend/requirements.txt and backend/requirements-dev.txt"
