#!/usr/bin/env bash
# Pre-release gate: all checks, security scans and the end-to-end stack smoke test.
# Usage: scripts/release-check.sh [-h|--help]
# Runs in order: scripts/check-all.sh, scripts/scan.sh (hadolint, gitleaks, trivy, dockle),
# scripts/stack-smoke.sh. Stops at the first failing stage. Needs Docker and a .env.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
"$ROOT/scripts/check-all.sh"
"$ROOT/scripts/scan.sh"
"$ROOT/scripts/stack-smoke.sh"
step "release check passed"
