"""Validate the live OpenAPI spec and compare it with the committed snapshot.

python scripts/check_openapi.py          # check (pre-commit)
python scripts/check_openapi.py --write  # regenerate backend/openapi.json
"""

import difflib
import json
import sys
from pathlib import Path

from openapi_spec_validator import validate

from freeflow.contract import render_openapi

SNAPSHOT = Path(__file__).resolve().parent.parent / "openapi.json"
REGEN = "scripts/gen-openapi.sh"


def main(argv: list[str]) -> int:
    live = render_openapi()
    validate(json.loads(live))
    if "--write" in argv:
        SNAPSHOT.write_text(live, encoding="utf-8")
        print(f"wrote {SNAPSHOT}")
        return 0
    committed = SNAPSHOT.read_text(encoding="utf-8") if SNAPSHOT.exists() else ""
    if committed == live:
        return 0
    diff = difflib.unified_diff(
        committed.splitlines(),
        live.splitlines(),
        "backend/openapi.json (committed)",
        "live spec",
        lineterm="",
    )
    print("\n".join(list(diff)[:80]), file=sys.stderr)
    print(
        f"\nOpenAPI contract drifted from backend/openapi.json.\n"
        f"If the change is intended, run {REGEN} and commit the result.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
