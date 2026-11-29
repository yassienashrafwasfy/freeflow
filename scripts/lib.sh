#!/usr/bin/env bash
# Shared helpers, sourced by the other scripts (not meant to be run directly).
# shellcheck disable=SC2034  # variables are used by the sourcing scripts

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEV_PROJECT="${FREEFLOW_DEV_PROJECT:-freeflow-dev}"
DEV_COMPOSE=(docker compose -p "$DEV_PROJECT" -f "$ROOT/docker-compose.dev.yml")

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# True when cargo is usable (rustup installs it in ~/.cargo/bin, often not on PATH).
have_cargo() {
  [[ -d "$HOME/.cargo/bin" ]] && PATH="$HOME/.cargo/bin:$PATH"
  command -v cargo >/dev/null 2>&1
}

# Print the leading comment block of the calling script (its --help text).
print_help() {
  sed -n '2,/^[^#]/{/^#/s/^# \{0,1\}//p}' "$1"
}

# usage: wants_help "$@"  -> true when -h/--help is among the arguments
wants_help() {
  local a
  for a in "$@"; do [[ "$a" == -h || "$a" == --help ]] && return 0; done
  return 1
}

need() {
  local c
  for c in "$@"; do command -v "$c" >/dev/null 2>&1 || die "'$c' is required but not installed"; done
}

# Wait until the dev Postgres answers pg_isready (max ~60 s).
wait_dev_db() {
  local i
  for i in $(seq 1 60); do
    if "${DEV_COMPOSE[@]}" exec -T db pg_isready -U freeflow -d freeflow >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

# Run a command under resource caps. Node cannot run under `ulimit -v`
# (WebAssembly reservations), so only cgroup/CPU limits are used here.
capped() {
  if systemd-run --user --scope -q true >/dev/null 2>&1; then
    nice -n 10 systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 -p CPUQuota=400% "$@"
  else
    nice -n 10 "$@"
  fi
}
