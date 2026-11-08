"""Deterministic rendering of the OpenAPI contract (shared by script and tests)."""

import json

from freeflow.config import Settings
from freeflow.main import create_app


def render_openapi() -> str:
    """The live spec as stable JSON: sorted keys, indent 2, trailing newline.

    Spec generation never touches the lifespan, so no database is needed.
    """
    spec = create_app(Settings()).openapi()
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
