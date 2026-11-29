"""Shared Given/When/Then step definitions for every feature file."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from pytest_bdd import given, parsers, then, when

from freeflow.storage import MemoryStorage
from tests.api.versions_support import textured_png
from tests.bdd.world import World
from tests.conftest import PASSWORD, png_bytes
from tests.fixtures.datasets import LAYOUTS, zip_bytes

# --- auth ---------------------------------------------------------------


@given(parsers.parse('a registered user "{email}"'))
@given(parsers.parse('I am logged in as "{email}"'))
def registered_user(world: World, email: str) -> None:
    assert world.register(email).status_code == 201
    assert world.login(email).status_code == 200


@when(parsers.parse('I register with email "{email}" and password "{password}"'))
def register(world: World, email: str, password: str) -> None:
    world.register(email, password)


@when(parsers.parse('I log in with email "{email}" and password "{password}"'))
def login(world: World, email: str, password: str) -> None:
    world.login(email, password)


@when("I request my profile")
def profile(world: World) -> None:
    world.call("GET", "/api/auth/me")


@when(parsers.parse('I request my profile with the header "{value}"'))
def profile_with_header(world: World, value: str) -> None:
    world.resp = world.runner.run(
        world.client.get("/api/auth/me", headers={"Authorization": value})
    )


@when("I list projects without logging in")
def anonymous_projects(world: World) -> None:
    world.resp = world.runner.run(world.client.get("/api/projects"))


@then("I receive an access token")
def has_token(world: World) -> None:
    assert world.resp.json()["access_token"]


@then(parsers.parse('the profile email is "{email}"'))
def profile_email(world: World, email: str) -> None:
    assert world.resp.json()["email"] == email


@then("the response never contains the password")
def no_password(world: World) -> None:
    assert PASSWORD not in world.resp.text
    assert "password" not in world.resp.text


@then(parsers.parse("the response status is {code:d}"))
def status_is(world: World, code: int) -> None:
    assert world.resp.status_code == code, world.resp.text


@then(parsers.parse('the error detail is "{detail}"'))
def detail_is(world: World, detail: str) -> None:
    assert world.resp.json()["detail"] == detail


# --- projects & classes -----------------------------------------------------


@given(parsers.parse('I have a project "{name}"'))
def project(world: World, name: str) -> None:
    r = world.call("POST", "/api/projects", json={"name": name})
    assert r.status_code == 201
    world.project_id = r.json()["id"]
    world.class_ids = {}


def _add_class(world: World, name: str) -> None:
    r = world.call(
        "POST", f"/api/projects/{world.project_id}/classes", json={"name": name}
    )
    if r.status_code == 201:
        world.class_ids[name] = r.json()["id"]


@given(parsers.parse('the project has the classes "{names}"'))
def project_classes(world: World, names: str) -> None:
    for n in names.split(","):
        _add_class(world, n.strip())
        assert world.resp.status_code == 201


@when(parsers.parse('I add the class "{name}"'))
def add_class(world: World, name: str) -> None:
    _add_class(world, name)


@when(parsers.parse('I delete the class "{name}"'))
def delete_class(world: World, name: str) -> None:
    world.call(
        "DELETE", f"/api/projects/{world.project_id}/classes/{world.class_ids[name]}"
    )


@when("I list the classes")
def list_classes(world: World) -> None:
    world.call("GET", f"/api/projects/{world.project_id}/classes")


@then(parsers.parse('the classes in order are "{names}"'))
def classes_order(world: World, names: str) -> None:
    list_classes(world)
    assert [c["name"] for c in world.resp.json()] == [
        n.strip() for n in names.split(",")
    ]


@then(parsers.parse('the class "{name}" has hotkey position {pos:d}'))
def class_position(world: World, name: str, pos: int) -> None:
    list_classes(world)
    got = {c["name"]: c["position"] for c in world.resp.json()}
    assert got[name] == pos


@then("the class positions are contiguous from 0")
def contiguous(world: World) -> None:
    list_classes(world)
    assert [c["position"] for c in world.resp.json()] == list(
        range(len(world.resp.json()))
    )


@then("every class has a color")
def colors(world: World) -> None:
    list_classes(world)
    assert all(
        c["color"].startswith("#") and len(c["color"]) == 7 for c in world.resp.json()
    )


# --- images ---------------------------------------------------------------------


@given(parsers.parse('the project has an image "{name}" of {w:d}x{h:d}'))
@when(parsers.parse('I upload an image "{name}" of {w:d}x{h:d}'))
def upload_image(world: World, name: str, w: int, h: int) -> None:
    r = world.call(
        "POST",
        f"/api/projects/{world.project_id}/images",
        files=[("files", (name, png_bytes(w, h), "image/png"))],
    )
    assert r.status_code == 201
    world.image_ids[name] = world.last_image = r.json()[0]["id"]


@when(parsers.parse('I upload a text file named "{name}" as an image'))
def upload_text(world: World, name: str) -> None:
    world.call(
        "POST",
        f"/api/projects/{world.project_id}/images",
        files=[("files", (name, b"not an image", "text/plain"))],
    )


@then(parsers.parse('the image list shows "{name}" as {w:d}x{h:d}'))
def image_listed(world: World, name: str, w: int, h: int) -> None:
    world.call("GET", f"/api/projects/{world.project_id}/images")
    got = {i["filename"]: (i["width"], i["height"]) for i in world.resp.json()}
    assert got[name] == (w, h)


@then(parsers.parse("the project has {n:d} images"))
def image_count(world: World, n: int) -> None:
    world.call("GET", f"/api/projects/{world.project_id}/images")
    assert len(world.resp.json()) == n


@then(parsers.parse('downloading "{name}" returns the original bytes'))
def download(world: World, name: str) -> None:
    r = world.call("GET", f"/api/images/{world.image_ids[name]}/content")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


# --- labeling ---------------------------------------------------------------------


def _put(world: World, boxes: list[dict[str, object]]) -> None:
    world.call("PUT", f"/api/images/{world.last_image}/annotations", json=boxes)


@given(parsers.parse('I draw a "{cls}" box at {x:g},{y:g} sized {w:g}x{h:g}'))
@when(parsers.parse('I draw a "{cls}" box at {x:g},{y:g} sized {w:g}x{h:g}'))
def draw_one(world: World, cls: str, x: float, y: float, w: float, h: float) -> None:
    _put(world, [{"class_id": world.class_ids[cls], "x": x, "y": y, "w": w, "h": h}])


@when("I save these boxes")
def draw_many(world: World, datatable: list[list[str]]) -> None:
    rows = datatable[1:]
    _put(
        world,
        [
            {
                "class_id": world.class_ids[c],
                "x": float(x),
                "y": float(y),
                "w": float(w),
                "h": float(h),
            }
            for c, x, y, w, h in rows
        ],
    )


@when("I clear all boxes")
def clear(world: World) -> None:
    _put(world, [])


@when("I draw a box with an unknown class")
def unknown_class(world: World) -> None:
    _put(world, [{"class_id": 99999, "x": 1, "y": 1, "w": 5, "h": 5}])


@then(parsers.parse("the image has {n:d} annotations"))
def annotation_count(world: World, n: int) -> None:
    world.call("GET", f"/api/images/{world.last_image}/annotations")
    assert len(world.resp.json()) == n


@then(parsers.parse("the first annotation is the box {x:g},{y:g} sized {w:g}x{h:g}"))
def first_box(world: World, x: float, y: float, w: float, h: float) -> None:
    world.call("GET", f"/api/images/{world.last_image}/annotations")
    a = world.resp.json()[0]
    assert (a["x"], a["y"], a["w"], a["h"]) == (x, y, w, h)


@then(parsers.parse('the image list reports {n:d} annotations for "{name}"'))
def list_reports(world: World, n: int, name: str) -> None:
    world.call("GET", f"/api/projects/{world.project_id}/images")
    got = {i["filename"]: i["annotation_count"] for i in world.resp.json()}
    assert got[name] == n


# --- privacy ----------------------------------------------------------------------


@when(parsers.parse('"{email}" tries to {what}'))
def intruder(world: World, email: str, what: str) -> None:
    pid, iid = world.project_id, world.last_image
    routes: dict[str, tuple[str, str, dict[str, Any]]] = {
        "list the project's classes": ("GET", f"/api/projects/{pid}/classes", {}),
        "list the project's images": ("GET", f"/api/projects/{pid}/images", {}),
        "download the image": ("GET", f"/api/images/{iid}/content", {}),
        "get the image's download URLs": ("GET", f"/api/images/{iid}/url", {}),
        "request upload URLs": (
            "POST",
            f"/api/projects/{pid}/uploads",
            {
                "json": {
                    "files": [
                        {"filename": "x.png", "content_type": "image/png", "size": 9}
                    ]
                }
            },
        ),
        "complete uploads": (
            "POST",
            f"/api/projects/{pid}/uploads/complete",
            {"json": {"upload_ids": [1]}},
        ),
        "read the annotations": ("GET", f"/api/images/{iid}/annotations", {}),
        "overwrite the annotations": (
            "PUT",
            f"/api/images/{iid}/annotations",
            {"json": []},
        ),
        "export the project": ("GET", f"/api/projects/{pid}/export?format=coco", {}),
        "import a dataset": (
            "POST",
            f"/api/projects/{pid}/import?format=yolo",
            {"files": {"file": ("d.zip", LAYOUTS[0].zip, "application/zip")}},
        ),
        "add a class": (
            "POST",
            f"/api/projects/{pid}/classes",
            {"json": {"name": "x"}},
        ),
        "assign the image to a split": (
            "PUT",
            f"/api/images/{iid}/split",
            {"json": {"split": "test"}},
        ),
        "bulk assign splits": (
            "PUT",
            f"/api/projects/{pid}/splits",
            {"json": {"test": [iid]}},
        ),
        "read the split counts": ("GET", f"/api/projects/{pid}/splits", {}),
        "create a version": (
            "POST",
            f"/api/projects/{pid}/versions",
            {"json": {"name": "x"}},
        ),
        "list the versions": ("GET", f"/api/projects/{pid}/versions", {}),
        "read the version": ("GET", f"/api/versions/{world.versions[-1]}", {}),
        "list the version's images": (
            "GET",
            f"/api/versions/{world.versions[-1]}/images",
            {},
        ),
        "export the version": (
            "GET",
            f"/api/versions/{world.versions[-1]}/export?format=coco",
            {},
        ),
        "delete the version": ("DELETE", f"/api/versions/{world.versions[-1]}", {}),
    }
    method, url, kw = routes[what]
    world.call(method, url, who=email, **kw)


@then(parsers.parse('"{email}" sees no projects'))
def sees_none(world: World, email: str) -> None:
    world.call("GET", "/api/projects", who=email)
    assert world.resp.json() == []


@then(parsers.parse('"{email}" sees {n:d} project'))
def sees_n(world: World, email: str, n: int) -> None:
    world.call("GET", "/api/projects", who=email)
    assert len(world.resp.json()) == n


# --- export -----------------------------------------------------------------------


@when(parsers.parse('I export the project as "{fmt}"'))
def export(world: World, fmt: str) -> None:
    world.call("GET", f"/api/projects/{world.project_id}/export?format={fmt}")


@then(parsers.parse('the archive contains "{names}"'))
def archive_contains(world: World, names: str) -> None:
    assert {n.strip() for n in names.split(",")} <= set(world.zip().namelist())


@then(parsers.parse('the archive file "{name}" reads "{text}"'))
def archive_text(world: World, name: str, text: str) -> None:
    assert world.zip().read(name).decode() == text.replace("\\n", "\n")


@then(parsers.parse('the archive file "{name}" is empty'))
def archive_empty(world: World, name: str) -> None:
    assert world.zip().read(name) == b""


@then(parsers.parse('the archive file "{name}" contains "{text}"'))
def archive_has(world: World, name: str, text: str) -> None:
    assert text in world.zip().read(name).decode()


@then(parsers.parse('the COCO bbox of the first annotation is "{bbox}"'))
def coco_bbox(world: World, bbox: str) -> None:
    coco = json.loads(world.zip().read("annotations.json"))
    assert coco["annotations"][0]["bbox"] == json.loads(bbox)


@then(parsers.parse('the COCO categories are "{names}"'))
def coco_cats(world: World, names: str) -> None:
    coco = json.loads(world.zip().read("annotations.json"))
    assert [c["name"] for c in coco["categories"]] == [
        n.strip() for n in names.split(",")
    ]


# --- import -----------------------------------------------------------------------


def _import(world: World, fmt: str, data: bytes) -> None:
    world.call(
        "POST",
        f"/api/projects/{world.project_id}/import?format={fmt}",
        files={"file": ("dataset.zip", data, "application/zip")},
    )


@given(parsers.parse('I import the "{layout}" sample dataset as "{fmt}"'))
@when(parsers.parse('I import the "{layout}" sample dataset as "{fmt}"'))
def import_sample(world: World, layout: str, fmt: str) -> None:
    _import(world, fmt, next(x for x in LAYOUTS if x.id == layout).zip)


class _RejectsAfterTheFirstPut(MemoryStorage):
    def put(self, key: str, data: bytes, content_type: str) -> None:
        if self._blobs:
            raise OSError("storage unavailable")
        super().put(key, data, content_type)


@given("object storage rejects every write after the first one")
def storage_rejects_writes(world: World) -> None:
    world.storage = _RejectsAfterTheFirstPut()
    world.app.state.storage = world.storage


@when(
    parsers.parse(
        'I import the "{layout}" sample dataset as "{fmt}" and storage fails midway'
    )
)
def import_with_failing_storage(world: World, layout: str, fmt: str) -> None:
    try:
        import_sample(world, layout, fmt)
    except OSError as e:
        world.failure = e


@then("the import fails with a storage error")
def import_failed_on_storage(world: World) -> None:
    assert isinstance(world.failure, OSError)


@then("no image objects are left in object storage")
def no_objects(world: World) -> None:
    keys = world.storage.keys()  # MemoryStorage's sorted list, not a dict view
    assert [k for k in keys if k.startswith("projects/")] == []


@when("I import a YOLO archive with several invalid labels")
def import_invalid(world: World) -> None:
    label = "0 0.5 0.5 0.2 0.2\n7 0.5 0.5 0.2 0.2\n0 0.5 0.5 0 0.2"
    _import(
        world,
        "yolo",
        zip_bytes(
            {
                "classes.txt": b"cat\ndog\n",
                "images/a.png": png_bytes(200, 100),
                "labels/a.txt": label.encode(),
                "labels/ghost.txt": b"0 0.5 0.5 0.2 0.2",
            }
        ),
    )


@when("I import a YOLO archive with a box spilling over the image edge")
def import_spilling(world: World) -> None:
    _import(
        world,
        "yolo",
        zip_bytes(
            {
                "classes.txt": b"cat\n",
                "images/a.png": png_bytes(200, 100),
                "labels/a.txt": b"0 0.05 0.05 0.3 0.3",
            }
        ),
    )
    imported = world.resp
    world.call("GET", f"/api/projects/{world.project_id}/images")
    world.last_image = world.resp.json()[0]["id"]
    world.resp = imported  # later steps assert on the import response


@when(
    parsers.parse(
        'I copy the project into a new project "{name}"'
        ' through a "{fmt}" export and import'
    )
)
def round_trip(world: World, name: str, fmt: str) -> None:
    export = f"/api/projects/{{}}/export?format={fmt}"
    first = world.call("GET", export.format(world.project_id)).content
    world.call("POST", "/api/projects", json={"name": name})
    world.project_id = world.resp.json()["id"]
    _import(world, fmt, first)
    assert world.resp.status_code == 201, world.resp.text
    second = world.call("GET", export.format(world.project_id)).content
    world.exports = (first, second)


def _files(data: bytes) -> dict[str, bytes]:
    z = zipfile.ZipFile(io.BytesIO(data))
    return {n: z.read(n) for n in z.namelist()}


@then(parsers.parse('the export has a "{folder}" folder'))
def export_has_folder(world: World, folder: str) -> None:
    names = _files(world.exports[1])
    assert any(n.startswith(f"{folder}/") for n in names), sorted(names)


@then("the two exports contain identical files")
def exports_match(world: World) -> None:
    first, second = (_files(d) for d in world.exports)
    assert first and first == second


@then(
    parsers.parse(
        "the import reports {i:d} images, {a:d} annotations and {c:d} clamped boxes"
    )
)
def import_report(world: World, i: int, a: int, c: int) -> None:
    body = world.resp.json()
    got = (body["images_imported"], body["annotations_imported"], body["boxes_clamped"])
    assert got == (i, a, c), body


@then(parsers.parse("the import skipped {n:d} duplicate images"))
def import_duplicates(world: World, n: int) -> None:
    assert len(world.resp.json()["duplicates"]) == n


@then(parsers.parse('the import created the classes "{names}"'))
def import_classes(world: World, names: str) -> None:
    assert world.resp.json()["classes_created"] == [n.strip() for n in names.split(",")]


@then("the project has no classes")
def no_classes(world: World) -> None:
    list_classes(world)
    assert world.resp.json() == []


@then(parsers.parse('the problems include "{text}" in "{file}" at "{location}"'))
def problem_listed(world: World, text: str, file: str, location: str) -> None:
    items = world.resp.json()["detail"]
    assert any(
        text in i["message"] and i["file"] == file and i["location"] == location
        for i in items
    ), items


@then(parsers.parse('the problems include "{text}" in "{file}"'))
def problem_listed_for_file(world: World, text: str, file: str) -> None:
    problem_listed(world, text, file, "")


# --- splits -----------------------------------------------------------------------


@when(parsers.parse('I assign the image "{name}" to the split "{split}"'))
def assign_split(world: World, name: str, split: str) -> None:
    world.call(
        "PUT", f"/api/images/{world.image_ids[name]}/split", json={"split": split}
    )


@when(parsers.parse('I clear the split of the image "{name}"'))
def clear_split(world: World, name: str) -> None:
    world.call(
        "PUT", f"/api/images/{world.image_ids[name]}/split", json={"split": None}
    )


@when(
    parsers.parse(
        'I bulk assign "{a}" to train, "{b}" to val and "{c}" to test',
    )
)
def bulk_assign(world: World, a: str, b: str, c: str) -> None:
    ids = world.image_ids
    world.call(
        "PUT",
        f"/api/projects/{world.project_id}/splits",
        json={"train": [ids[a]], "val": [ids[b]], "test": [ids[c]]},
    )


@when(parsers.parse('I bulk assign "{name}" to train and to val'))
def bulk_assign_twice(world: World, name: str) -> None:
    i = world.image_ids[name]
    world.call(
        "PUT",
        f"/api/projects/{world.project_id}/splits",
        json={"train": [i], "val": [i]},
    )


@then(
    parsers.parse(
        "the split counts are train {t:d}, val {v:d}, test {e:d}, unassigned {u:d}"
    )
)
def split_counts(world: World, t: int, v: int, e: int, u: int) -> None:
    world.call("GET", f"/api/projects/{world.project_id}/splits")
    assert world.resp.json() == {
        "train": t,
        "val": v,
        "test": e,
        "unassigned": u,
        "total": t + v + e + u,
    }


def _split_of(world: World, name: str) -> str | None:
    world.call("GET", f"/api/projects/{world.project_id}/images")
    got: dict[str, str | None] = {i["filename"]: i["split"] for i in world.resp.json()}
    return got[name]


@then(parsers.parse('the split of "{name}" is "{split}"'))
def split_is(world: World, name: str, split: str) -> None:
    assert _split_of(world, name) == split


@then(parsers.parse('the split of "{name}" is unassigned'))
def split_is_unassigned(world: World, name: str) -> None:
    assert _split_of(world, name) is None


# --- dataset versions ---------------------------------------------------------------


@given(parsers.parse("the project has {n:d} textured images with a box each"))
def textured_images(world: World, n: int) -> None:
    files = [("files", (f"t{i}.png", textured_png(i), "image/png")) for i in range(n)]
    r = world.call("POST", f"/api/projects/{world.project_id}/images", files=files)
    assert r.status_code == 201
    class_id = next(iter(world.class_ids.values()))
    for image in r.json():
        world.image_ids[image["filename"]] = world.last_image = image["id"]
        box = [{"class_id": class_id, "x": 8, "y": 6, "w": 20, "h": 16}]
        world.call("PUT", f"/api/images/{image['id']}/annotations", json=box)


@given("I have built a dataset version")
def built_version(world: World) -> None:
    create_version(world, "built", "{}")
    world.build_versions()


@when(parsers.parse('I create a version named "{name}" with config {config}'))
def create_version(world: World, name: str, config: str) -> None:
    body = {"name": name, **json.loads(config)}
    world.call("POST", f"/api/projects/{world.project_id}/versions", json=body)
    if world.resp.status_code == 202:
        world.versions.append(world.resp.json()["id"])


@when(parsers.parse('I create a version named "{name}"'))
def create_default_version(world: World, name: str) -> None:
    create_version(world, name, "{}")


@when("the worker builds the queued versions")
def run_worker(world: World) -> None:
    world.build_versions()


@when("I clear the boxes of every image")
def clear_boxes(world: World) -> None:
    for image_id in world.image_ids.values():
        world.call("PUT", f"/api/images/{image_id}/annotations", json=[])


@when("I delete the version")
def delete_version(world: World) -> None:
    world.call("DELETE", f"/api/versions/{world.versions[-1]}")


@when(parsers.parse('I export the version as "{fmt}"'))
def export_version(world: World, fmt: str) -> None:
    world.call("GET", f"/api/versions/{world.versions[-1]}/export?format={fmt}")
    world.exports = (world.exports[1], world.resp.content)  # the last two


@when("I list the version's images")
def list_version_images(world: World) -> None:
    world.call("GET", f"/api/versions/{world.versions[-1]}/images?limit=1000")


def _version(world: World, index: int = -1) -> dict[str, Any]:
    r = world.call("GET", f"/api/versions/{world.versions[index]}")
    assert r.status_code == 200
    body: dict[str, Any] = r.json()
    return body


@then(parsers.parse('the version is "{status}"'))
def version_status(world: World, status: str) -> None:
    assert _version(world)["status"] == status


@then(parsers.parse("the version is number {n:d}"))
def version_number(world: World, n: int) -> None:
    assert _version(world)["number"] == n


@then(parsers.parse("the version holds {n:d} images"))
def version_images_count(world: World, n: int) -> None:
    assert _version(world)["stats"]["images"] == n


@then(parsers.parse("the version holds {n:d} annotations"))
def version_annotations_count(world: World, n: int) -> None:
    assert _version(world)["stats"]["annotations"] == n


@then(parsers.parse("the version has {n:d} {origin} images"))
def version_origin_count(world: World, n: int, origin: str) -> None:
    assert _version(world)["stats"]["by_origin"][origin] == n


@then(parsers.parse("every image of the version is {w:d}x{h:d}"))
def version_image_size(world: World, w: int, h: int) -> None:
    world.call("GET", f"/api/versions/{world.versions[-1]}/images?limit=1000")
    sizes = {(i["width"], i["height"]) for i in world.resp.json()["items"]}
    assert sizes == {(w, h)}


@then("augmented images appear only in the train split")
def augmented_only_in_train(world: World) -> None:
    world.call("GET", f"/api/versions/{world.versions[-1]}/images?limit=1000")
    items = world.resp.json()["items"]
    assert {i["split"] for i in items if i["origin"] != "original"} == {"train"}


@then("the version records its seed")
def version_seed(world: World) -> None:
    seed = _version(world)["config"]["splits"]["seed"]
    assert isinstance(seed, int)


@then("the two versions have the same images in the same splits")
def same_versions(world: World) -> None:
    pages = []
    for vid in world.versions[-2:]:
        r = world.call("GET", f"/api/versions/{vid}/images?limit=1000")
        pages.append(
            [(i["source_image_id"], i["split"], i["origin"]) for i in r.json()["items"]]
        )
    assert pages[0] == pages[1] and pages[0]


@then("the version no longer exists")
def version_gone(world: World) -> None:
    r = world.call("GET", f"/api/versions/{world.versions[-1]}")
    assert r.status_code == 404
