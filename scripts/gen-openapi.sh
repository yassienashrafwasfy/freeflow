#!/usr/bin/env bash
# Regenerate backend/openapi.json (sorted keys, indent 2, trailing newline).
set -euo pipefail
if [[ "${1:-}" == -h || "${1:-}" == --help ]]; then
  cat <<'USAGE'
Regenerate backend/openapi.json (sorted keys, indent 2, trailing newline).
Usage: scripts/gen-openapi.sh [-h|--help]
USAGE
  exit 0
fi
cd "$(dirname "$0")/../backend"
uv run python scripts/check_openapi.py --write
