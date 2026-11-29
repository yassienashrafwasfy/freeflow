"""Property-based contract test: the app must honour its own OpenAPI spec.

Runs in-process against the ASGI app (no server). Schemathesis drives the app's
lifespan on its own event loop, so these tests are plain sync functions. Each
xdist worker uses its own database (``worker_db_url``).
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import cache
from typing import Any

import pytest
import schemathesis
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from requests.structures import CaseInsensitiveDict
from schemathesis.python import asgi
from schemathesis.specs.openapi.checks import (
    allow_header_conformance,
    positive_data_acceptance,
)

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage
from tests.conftest import PASSWORD, TEST_SECRET, worker_db_url

_UPLOAD = "POST /api/projects/{project_id}/images"
_IMPORT = "POST /api/projects/{project_id}/import"
_VERSION = "POST /api/projects/{project_id}/versions"
_APP = create_app(
    Settings(database_url=worker_db_url(), jwt_secret=TEST_SECRET), MemoryStorage()
)
# email-validator rejects reserved TLDs (.test, .invalid ...) that the generic
# ``format: email`` strategy produces, so generate deliverable-looking addresses.
schemathesis.openapi.format(
    "email", st.from_regex(r"[a-z][a-z0-9]{0,15}@example\.com", fullmatch=True)
)
_SCHEMA = schemathesis.openapi.from_asgi("/openapi.json", _APP)


@cache
def _token() -> str:
    creds = {"email": "fuzz@example.com", "password": PASSWORD}
    with asgi.get_client(_APP) as client:  # type: ignore[arg-type]
        client.post("/api/auth/register", json=creds)  # 409 on reruns is fine
        token: str = client.post("/api/auth/login", json=creds).json()["access_token"]
    return token


class _BearerAuth:
    """Tells schemathesis how to authenticate, so its auth checks stay meaningful."""

    def get(self, case: schemathesis.Case[Any], ctx: schemathesis.AuthContext) -> str:
        return _token()

    def set(
        self, case: schemathesis.Case[Any], data: str, ctx: schemathesis.AuthContext
    ) -> None:
        if case.headers is None:
            case.headers = CaseInsensitiveDict()
        case.headers["Authorization"] = f"Bearer {data}"


@pytest.fixture(scope="module", autouse=True)
def _dispose_app() -> Iterator[None]:
    yield
    asgi.shutdown_lifespans()  # close the pool before other tests reset the DB


@_SCHEMA.auth(_BearerAuth)
@_SCHEMA.parametrize()
@settings(
    max_examples=20,
    derandomize=True,
    deadline=None,
    suppress_health_check=list(HealthCheck),
)
def test_api_conforms_to_spec(case: schemathesis.Case[Any]) -> None:
    """No 5xx, only documented statuses/content types, bodies match the schema."""
    # Starlette's 405 ``Allow`` lists only one of several same-path routes
    # (framework behaviour), so allow_header_conformance is excluded.
    excluded = [allow_header_conformance]
    if case.operation.label in (_UPLOAD, _IMPORT):
        # "valid" per the spec is any file, but the app (rightly) wants an image / zip.
        excluded.append(positive_data_acceptance)
    if case.operation.label == _VERSION:
        # Rules JSON Schema cannot express (ratios add up to 1, each augmentation
        # type once) and project-dependent limits reject schema-valid bodies.
        excluded.append(positive_data_acceptance)
    case.call_and_validate(excluded_checks=excluded)
