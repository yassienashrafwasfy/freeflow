"""Every operation in the live OpenAPI spec must be fully documented."""

from __future__ import annotations

from importlib.metadata import version
from typing import Any

import pytest
from fastapi import FastAPI
from openapi_spec_validator import validate

from freeflow.main import create_app

_METHODS = {"get", "put", "post", "delete", "patch"}
_PUBLIC = {("post", "/api/auth/register"), ("post", "/api/auth/login")}
_PUBLIC_PATHS = {"/healthz"}


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    spec: dict[str, Any] = create_app().openapi()
    return spec


def _operations(
    spec: dict[str, Any],
) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method, path, op)
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in _METHODS
    ]


def _protected(method: str, path: str) -> bool:
    return (method, path) not in _PUBLIC and path not in _PUBLIC_PATHS


def _has_inputs(op: dict[str, Any]) -> bool:
    return bool(op.get("parameters") or op.get("requestBody"))


def _success(op: dict[str, Any]) -> dict[str, Any]:
    codes = [c for c in op["responses"] if c.startswith("2")]
    assert len(codes) == 1, f"expected exactly one 2xx, got {codes}"
    success: dict[str, Any] = op["responses"][codes[0]]
    return success


def test_spec_is_valid_openapi(spec: dict[str, Any]) -> None:
    validate(spec)


def test_app_metadata(spec: dict[str, Any]) -> None:
    assert spec["info"]["title"] == "freeflow"
    assert spec["info"]["version"] == version("freeflow")
    assert spec["info"]["description"]


def test_bearer_security_scheme_declared(spec: dict[str, Any]) -> None:
    schemes = spec["components"]["securitySchemes"]
    assert [(s["type"], s["scheme"]) for s in schemes.values()] == [("http", "bearer")]


def test_there_are_operations(spec: dict[str, Any]) -> None:
    assert len(_operations(spec)) >= 14


def test_operation_ids_unique_and_snake_case(spec: dict[str, Any]) -> None:
    ids = [op.get("operationId") for _, _, op in _operations(spec)]
    assert all(ids), "operationId missing"
    assert len(ids) == len(set(ids)), f"duplicate operationIds: {ids}"
    for i in ids:
        assert i is not None
        assert i == i.lower() and i.replace("_", "").isalnum(), i
        assert "api_" not in i, f"auto-generated operationId: {i}"


def test_every_operation_documented(spec: dict[str, Any]) -> None:
    problems: list[str] = []
    for method, path, op in _operations(spec):
        where = f"{method.upper()} {path}"
        for key in ("tags", "summary", "operationId"):
            if not op.get(key):
                problems.append(f"{where}: missing {key}")
        success = _success(op)
        if success.get("content") is None and not (
            method == "delete" and "204" in op["responses"]
        ):
            problems.append(f"{where}: success response has no content schema")
        for media in (success.get("content") or {}).values():
            if not media.get("schema"):
                problems.append(f"{where}: success media type without schema")
        codes = set(op["responses"])
        if _protected(method, path):
            if "401" not in codes:
                problems.append(f"{where}: protected but no 401")
            if not op.get("security"):
                problems.append(f"{where}: protected but no security requirement")
        elif op.get("security"):
            problems.append(f"{where}: public but lists security")
        if _has_inputs(op) and "422" not in codes:
            problems.append(f"{where}: has inputs but no 422")
        if op.get("requestBody") and "400" not in codes:
            problems.append(f"{where}: has a body but no 400 (undecodable body)")
        for code, resp in op["responses"].items():
            if not resp.get("description"):
                problems.append(f"{where}: {code} without description")
    assert not problems, "\n".join(problems)


def test_error_responses_use_shared_schema(spec: dict[str, Any]) -> None:
    for method, path, op in _operations(spec):
        for code, resp in op["responses"].items():
            if code in {"400", "401", "404", "409"}:
                ref = resp["content"]["application/json"]["schema"]["$ref"]
                assert ref.endswith("/ErrorOut"), f"{method} {path} {code}"


def test_path_parameters_ownership_implies_404(spec: dict[str, Any]) -> None:
    for method, path, op in _operations(spec):
        if "{" in path and _protected(method, path):
            assert "404" in op["responses"], f"{method.upper()} {path}"


@pytest.mark.parametrize("app", [create_app()], ids=["factory"])
def test_openapi_is_cached_and_stable(app: FastAPI) -> None:
    assert app.openapi() is app.openapi()
