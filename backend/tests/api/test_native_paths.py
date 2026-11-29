"""The accelerator really runs on what the API feeds it (and not just on test doubles).

The differential tests in ``tests/unit`` prove equal output; these prove the production
call sites hand over input the Rust side accepts, so a silent "always declines" bug
(e.g. a numpy float or a lazy sequence sneaking into the export path) cannot hide.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from freeflow.domain import native
from tests.api.test_export_api import labelled
from tests.api.test_import_api import import_zip, new_project
from tests.api.versions_support import (
    Headers,
    build_all,
    create_version,
    make_dataset,
)
from tests.fixtures.datasets import LAYOUTS

pytestmark = pytest.mark.skipif(
    not native.available(), reason="freeflow_native is not built"
)


class Spy:
    """Wraps the loaded module so every answer is recorded (None means "declined")."""

    def __init__(self, impl: Any) -> None:
        self.impl = impl
        self.answers: dict[str, list[Any]] = {}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        fn = getattr(self.impl, name)

        def call(*args: Any) -> Any:
            result = fn(*args)
            self.answers.setdefault(name, []).append(result)
            return result

        return call


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Iterator[Spy]:
    wrapper = Spy(native._impl)
    monkeypatch.setattr(native, "_impl", wrapper)
    native.configure("1")
    yield wrapper
    monkeypatch.undo()
    native.configure()


def accepted(spy: Spy, name: str) -> int:
    answers = spy.answers.get(name, [])
    assert answers, f"{name} was never called"
    assert all(a is not None for a in answers), f"{name} declined production input"
    return len(answers)


async def test_project_export_is_written_natively(
    client: httpx.AsyncClient, auth: Headers, spy: Spy
) -> None:
    pid = await labelled(client, auth)
    for fmt in ("voc", "coco"):
        r = await client.get(f"/api/projects/{pid}/export?format={fmt}", headers=auth)
        assert r.status_code == 200
    assert accepted(spy, "voc_write") == 2  # one file per image
    assert accepted(spy, "coco_json") == 1


async def test_version_export_is_written_natively(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, spy: Spy
) -> None:
    ds = await make_dataset(client, auth, 6)
    v = await create_version(client, auth, ds["id"])
    await build_all(app)
    for fmt in ("voc", "coco"):
        r = await client.get(
            f"/api/versions/{v['id']}/export?format={fmt}", headers=auth
        )
        assert r.status_code == 200
        assert zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert accepted(spy, "voc_write") >= 6
    assert accepted(spy, "coco_json") >= 1


async def test_voc_import_is_read_natively(
    client: httpx.AsyncClient, auth: Headers, spy: Spy
) -> None:
    layout = next(x for x in LAYOUTS if x.id == "voc-standard")
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "voc", layout.zip)
    assert r.status_code == 201, r.text
    assert accepted(spy, "voc_read") == 3
