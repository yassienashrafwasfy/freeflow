#!/usr/bin/env bash
# Security gate: lint Dockerfile, scan for leaked secrets, scan image for CVEs, audit image config.
# Usage: scripts/scan.sh [image-tag]    (builds the image if it doesn't exist)
set -euo pipefail
if [[ "${1:-}" == -h || "${1:-}" == --help ]]; then
  cat <<'USAGE'
Security gate: lint Dockerfile, scan for leaked secrets, scan image for CVEs, audit image config.
Usage: scripts/scan.sh [image-tag]    (builds the image if it doesn't exist)
USAGE
  exit 0
fi
cd "$(dirname "$0")/.."
IMAGE="${1:-freeflow-app:scan}"

step() { printf '\n==> %s\n' "$*"; }

step "hadolint (Dockerfile lint)"
docker run --rm -i hadolint/hadolint hadolint --failure-threshold warning - < Dockerfile

step "gitleaks (secrets in repo + history)"
docker run --rm -v "$PWD:/repo:ro" zricethezav/gitleaks:latest detect --source /repo --no-banner --redact

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  step "building $IMAGE"
  DOCKER_BUILDKIT=1 docker build -t "$IMAGE" .
fi

step "trivy (CVEs HIGH/CRITICAL + secrets in image)"
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache aquasec/trivy:latest \
  image --scanners vuln,secret --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$IMAGE"

step "dockle (image best practices)"
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock goodwithtech/dockle:latest \
  --exit-code 1 --exit-level warn "$IMAGE"

step "all scans passed"
