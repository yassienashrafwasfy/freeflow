"""Steps for the Rust accelerator switch (``FREEFLOW_NATIVE``)."""

from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, then

from freeflow.domain import native
from tests.bdd.steps import _files
from tests.bdd.world import World


def _use(mode: str) -> None:
    if mode == "on":
        if not native.available():
            pytest.skip("freeflow_native is not built (scripts/build-native.sh)")
        native.configure("1")
    else:
        native.configure("0")


@given(parsers.parse('the Rust accelerator is "{mode}"'))
def accelerator(mode: str, request: pytest.FixtureRequest) -> None:
    request.addfinalizer(native.configure)  # back to what FREEFLOW_NATIVE says
    _use(mode)


@then(parsers.parse('the "{fmt}" export is the same with the accelerator on and off'))
def same_both_ways(world: World, fmt: str) -> None:
    url = f"/api/projects/{world.project_id}/export?format={fmt}"
    exports = []
    for mode in ("off", "on"):
        _use(mode)
        exports.append(_files(world.call("GET", url).content))
    assert exports[0] and exports[0] == exports[1]
