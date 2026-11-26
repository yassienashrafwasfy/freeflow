"""Upload garbage collection corner cases."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from freeflow.maintenance import cleanup_uploads
from tests.api.test_images_api import setup_project
from tests.api.test_uploads_api import _backdate
from tests.conftest import FakeS3, png_bytes, presigned_upload

Auth = dict[str, str]


async def test_failing_to_delete_a_rejected_object_does_not_fail_the_call(
    app: FastAPI,
    client: httpx.AsyncClient,
    auth: Auth,
    fake_s3: FakeS3,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom(keys: list[str]) -> None:
        raise ConnectionError("storage down")

    monkeypatch.setattr(app.state.storage, "delete", boom)
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(client, fake_s3, auth, pid, [("a.png", b"junk")])
    assert r.status_code == 200
    assert r.json()["results"][0]["status"] == "failed"
    assert "could not delete 1 rejected objects" in caplog.text
    # the object is left for the cleanup job
    monkeypatch.undo()
    await _backdate(app, [r.json()["results"][0]["upload_id"]], 10)
    report = await cleanup_uploads(app.state.db, app.state.storage, 5)
    assert (report.sessions, report.objects) == (1, 1)
    assert app.state.storage.keys() == []


async def test_cleanup_of_only_finished_uploads_deletes_no_objects(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(client, fake_s3, auth, pid, [("a.png", png_bytes())])
    await _backdate(app, [r.json()["results"][0]["upload_id"]], 10)
    report = await cleanup_uploads(app.state.db, app.state.storage, 5)
    assert (report.sessions, report.objects) == (1, 0)
    assert len(app.state.storage.keys()) == 1
