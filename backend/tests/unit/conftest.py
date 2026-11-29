"""Run the importer/exporter suites against both implementations.

``native_mode`` is parametrised (``python`` and ``native``) for the modules below, so
every assertion in them holds for the pure-Python reference *and* for the Rust
accelerator, with the test files themselves unchanged. Other tests keep whatever mode
``FREEFLOW_NATIVE`` selects.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from freeflow.domain import native

MATRIX_MODULES = frozenset(
    {"test_importers", "test_exporters", "test_version_export", "test_dataset"}
)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if (
        "native_mode" in metafunc.fixturenames
        and metafunc.module.__name__.rsplit(".", 1)[-1] in MATRIX_MODULES
    ):
        metafunc.parametrize("native_mode", ["python", "native"], indirect=True)


@pytest.fixture(autouse=True)
def native_mode(request: pytest.FixtureRequest) -> Iterator[str]:
    mode: str = getattr(request, "param", "env")
    if mode == "env":
        yield mode
        return
    if mode == "native" and not native.available():
        pytest.skip("freeflow_native is not built (scripts/build-native.sh)")
    native.configure("0" if mode == "python" else "1")
    try:
        yield mode
    finally:
        native.configure()  # back to FREEFLOW_NATIVE from the environment
