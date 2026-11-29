#!/usr/bin/env bash
# Build the optional Rust accelerator (native/) and install it into the backend virtualenv.
# Usage: scripts/build-native.sh [--wheel DIR] [-h|--help]
#   (no option)  maturin develop --release: installs freeflow_native into backend/.venv
#   --wheel DIR  build a release wheel into DIR instead (what the Dockerfile does)
# Needs cargo (the toolchain in native/rust-toolchain.toml is picked up by rustup). Without
# cargo it exits 0 and says so: the backend runs on its pure-Python code, which stays the
# reference. `uv sync` removes the module again (exact sync), so run this after it.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
wheel_dir=""
while (($#)); do
  case "$1" in
    --wheel) wheel_dir="${2:?--wheel needs a directory}"; shift ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done
have_cargo || { info "cargo not found: skipping the Rust accelerator (pure Python is used)"; exit 0; }
need uv
step "freeflow_native (cargo $(cargo --version | cut -d' ' -f2))"
if [[ -n "$wheel_dir" ]]; then
  (cd "$ROOT/backend" && uv run maturin build --release -m ../native/Cargo.toml -o "$wheel_dir")
else
  (cd "$ROOT/backend" && uv run maturin develop --release -m ../native/Cargo.toml)
  (cd "$ROOT/backend" && uv run python -c "import freeflow_native; print('    loaded', freeflow_native.__file__)")
fi
