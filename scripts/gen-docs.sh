#!/usr/bin/env bash
# Generate (or, with --check, verify) the files under docs/ produced by tools/docgen.
set -euo pipefail
case "${1:-}" in
  -h|--help)
    cat <<'USAGE'
Usage: scripts/gen-docs.sh [--check]

  (no flag)  regenerate docs/db-design.md, traceability-matrix.{md,csv},
             monitoring-matrix.md and bdd-diagram.md
  --check    write nothing; exit 1 if any generated file is stale

Both modes exit 1 on a traceability problem (requirement without scenario/test,
untraced scenario or endpoint) or when the docs/README.md index misses a file.
USAGE
    exit 0 ;;
esac
cd "$(dirname "$0")/.."
PYTHONPATH=tools exec uv run --project backend python -m docgen "$@"
