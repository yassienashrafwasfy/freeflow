"""The committed backend/openapi.json must equal the live spec."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from freeflow.contract import render_openapi

BACKEND = Path(__file__).resolve().parents[2]
SNAPSHOT = BACKEND / "openapi.json"


def test_snapshot_matches_live_spec() -> None:
    assert (
        SNAPSHOT.read_text(encoding="utf-8") == render_openapi()
    ), "OpenAPI contract changed: run scripts/gen-openapi.sh and commit openapi.json"


def test_render_is_deterministic_and_canonical() -> None:
    text = render_openapi()
    assert text == render_openapi()
    assert text.endswith("}\n") and not text.endswith("\n\n")
    assert text.startswith('{\n  "')


def test_check_script_passes_on_clean_tree() -> None:
    r = subprocess.run(
        [sys.executable, "scripts/check_openapi.py"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (r.returncode, r.stderr) == (0, "")
