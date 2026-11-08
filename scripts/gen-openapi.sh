#!/usr/bin/env bash
# Regenerate backend/openapi.json (sorted keys, indent 2, trailing newline).
set -euo pipefail
cd "$(dirname "$0")/../backend"
uv run python scripts/check_openapi.py --write
