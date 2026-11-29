#!/usr/bin/env bash
# Gate for the Rust accelerator (native/): fmt, clippy, tests and "no unsafe".
# Usage: scripts/native-check.sh [-h|--help]
# Steps: cargo fmt --check; cargo clippy -D warnings (without and with the PyO3 layer);
# cargo test (pure cores, no Python needed); no `unsafe` anywhere in native/src.
# Without cargo it prints a skip notice and exits 0, so a machine that only runs the
# Python code is not blocked.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
have_cargo || { info "cargo not found: Rust gate skipped"; exit 0; }
need uv
cd "$ROOT/native"
step "cargo fmt --check"
cargo fmt --check
# The PyO3 build only needs *an* interpreter to read its ABI from.
PYO3_PYTHON="$(cd "$ROOT/backend" && uv run python -c 'import sys; print(sys.executable)')"
export PYO3_PYTHON
step "cargo clippy -D warnings"
cargo clippy --locked --no-default-features --all-targets -- -D warnings
cargo clippy --locked --all-targets -- -D warnings
step "cargo test"
cargo test --locked --no-default-features
step "no unsafe code"
if grep -rnw unsafe src; then die "unsafe is not allowed in native/src"; fi
info "none"
