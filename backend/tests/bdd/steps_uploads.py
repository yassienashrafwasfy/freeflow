"""Step definitions for uploads.feature (direct uploads, download URLs, thumbnails)."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image
from pytest_bdd import given, parsers, then, when
from sqlalchemy import text

from freeflow.thumbnails import generate_batch
from tests.bdd.world import World
from tests.conftest import png_bytes

# --- preparing files -----------------------------------------------------------------


@given(parsers.parse('I prepare the image files "{names}"'))
def prepare_files(world: World, names: str) -> None:
    for n, name in enumerate(x.strip() for x in names.split(",")):
        world.files[name] = png_bytes(200, 100, ("red", "green", "blue")[n % 3])
        world.files[name] += b""  # distinct colours keep the hashes distinct


@given(parsers.parse('I prepare the broken file "{name}"'))
def prepare_broken(world: World, name: str) -> None:
    world.files[name] = png_bytes(30, 30)[:-25]  # header intact, data truncated


@given(parsers.parse('I prepare the file "{name}" with the same bytes as "{other}"'))
def prepare_copy(world: World, name: str, other: str) -> None:
    world.files = {name: world.files[other]}


# --- presign / put / complete --------------------------------------------------------


def _specs(world: World) -> list[dict[str, Any]]:
    return [
        {"filename": n, "content_type": "image/png", "size": len(d)}
        for n, d in world.files.items()
    ]


@when("I request upload URLs for the prepared files")
def request_urls(world: World) -> None:
    r = world.call(
        "POST",
        f"/api/projects/{world.project_id}/uploads",
        json={"files": _specs(world)},
    )
    if r.status_code == 201:
        world.presigned = {u["filename"]: u for u in r.json()["uploads"]}


@when(
    parsers.parse(
        'I request an upload URL for "{name}" of type "{ctype}" and {size:d} bytes'
    )
)
def request_one_url(world: World, name: str, ctype: str, size: int) -> None:
    world.call(
        "POST",
        f"/api/projects/{world.project_id}/uploads",
        json={"files": [{"filename": name, "content_type": ctype, "size": size}]},
    )


@then(parsers.parse("every upload URL expires in {seconds:d} seconds"))
def urls_expire(world: World, seconds: int) -> None:
    assert world.presigned
    assert {u["expires_in"] for u in world.presigned.values()} == {seconds}


@when("I send each prepared file to its URL")
def send_files(world: World) -> None:
    for name, data in world.files.items():
        u = world.presigned[name]
        r = world.storage.serve("PUT", u["url"], u["headers"], data)
        assert r.status == 200, (name, r)


@when("I complete the uploads")
def complete(world: World) -> None:
    r = world.call(
        "POST",
        f"/api/projects/{world.project_id}/uploads/complete",
        json={"upload_ids": [u["upload_id"] for u in world.presigned.values()]},
    )
    if r.status_code == 200:
        world.report = {x["filename"]: x for x in r.json()["results"]}
        for name, res in world.report.items():
            if res["status"] == "ready":
                world.image_ids[name] = world.last_image = res["image"]["id"]


@given("I upload and complete the prepared files")
def upload_and_complete(world: World) -> None:
    request_urls(world)
    send_files(world)
    complete(world)


@then(parsers.parse('the report says "{name}" is "{status}"'))
def report_status(world: World, name: str, status: str) -> None:
    assert world.report[name]["status"] == status, world.report[name]


@then(parsers.parse('the report says "{name}" is "{status}" with "{error}"'))
def report_error(world: World, name: str, status: str, error: str) -> None:
    res = world.report[name]
    assert res["status"] == status
    assert error in res["error"], res


@then(parsers.parse('the report says "{name}" is a duplicate of "{other}"'))
def report_duplicate(world: World, name: str, other: str) -> None:
    res = world.report[name]
    assert res["status"] == "duplicate"
    assert res["duplicate_of"] == world.image_ids[other]


@then(parsers.parse('sending "{name}" with one extra byte is refused with {code:d}'))
def extra_byte(world: World, name: str, code: int) -> None:
    u = world.presigned[name]
    r = world.storage.serve("PUT", u["url"], u["headers"], world.files[name] + b"x")
    assert r.status == code


@then(parsers.parse('sending "{name}" as "{ctype}" is refused with {code:d}'))
def wrong_type(world: World, name: str, ctype: str, code: int) -> None:
    u = world.presigned[name]
    r = world.storage.serve("PUT", u["url"], {"Content-Type": ctype}, world.files[name])
    assert r.status == code


# --- download URLs -------------------------------------------------------------------


@when(parsers.parse('I ask for the download URLs of "{name}"'))
def ask_urls(world: World, name: str) -> None:
    world.call("GET", f"/api/images/{world.image_ids[name]}/url")
    world.urls = world.resp.json()


@then("the original URL serves the PNG bytes")
def original_served(world: World) -> None:
    r = world.storage.serve("GET", world.urls["url"], {})
    assert (r.status, r.body[:8]) == (200, b"\x89PNG\r\n\x1a\n")
    assert r.headers["Content-Type"] == "image/png"


@then("the original URL stops working after it expires")
def original_expires(world: World) -> None:
    now = world.storage.clock()
    world.storage.clock = lambda: now + world.urls["expires_in"] + 1
    assert world.storage.serve("GET", world.urls["url"], {}).status == 403


# --- thumbnails ----------------------------------------------------------------------


@given(parsers.parse('the project has an image "{name}" of {w:d}x{h:d}'))
def project_has_image(world: World, name: str, w: int, h: int) -> None:
    r = world.call(
        "POST",
        f"/api/projects/{world.project_id}/images",
        files=[("files", (name, png_bytes(w, h), "image/png"))],
    )
    assert r.status_code == 201
    world.image_ids[name] = world.last_image = r.json()[0]["id"]


@given(parsers.parse('the stored bytes of "{name}" are corrupted'))
def corrupt(world: World, name: str) -> None:
    async def key() -> str:
        async with world.app.state.db.sessions() as s:
            row = await s.execute(
                text("SELECT storage_key FROM images WHERE id = :i"),
                {"i": world.image_ids[name]},
            )
            return str(row.scalar_one())

    world.storage.put(world.runner.run(key()), b"garbage", "image/png")


@when("the thumbnails are generated")
def generate(world: World) -> None:
    async def drain() -> None:
        st = world.app.state
        while await generate_batch(st.db, st.storage, st.settings):
            pass

    world.runner.run(drain())


def _listed(world: World, name: str) -> dict[str, Any]:
    world.call("GET", f"/api/projects/{world.project_id}/images")
    found: dict[str, Any] = {i["filename"]: i for i in world.resp.json()}[name]
    return found


@given(parsers.parse('the image list shows no thumbnail for "{name}"'))
@then(parsers.parse('the image list shows no thumbnail for "{name}"'))
def no_thumbnail(world: World, name: str) -> None:
    assert _listed(world, name)["thumbnail_url"] is None


@then(parsers.parse('the image list shows a thumbnail for "{name}"'))
def has_thumbnail(world: World, name: str) -> None:
    assert _listed(world, name)["thumbnail_url"]


@then(parsers.parse('the thumbnail of "{name}" is a WebP image of {w:d}x{h:d}'))
def thumbnail_is(world: World, name: str, w: int, h: int) -> None:
    r = world.storage.serve("GET", _listed(world, name)["thumbnail_url"], {})
    assert r.status == 200
    im = Image.open(io.BytesIO(r.body))
    assert (im.format, im.size) == ("WEBP", (w, h))


@then(parsers.parse('the thumbnail status of "{name}" is "{status}"'))
def thumbnail_status(world: World, name: str, status: str) -> None:
    assert _listed(world, name)["thumbnail_status"] == status
