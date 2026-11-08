"""Shared Given/When/Then step definitions for every feature file."""

from __future__ import annotations

import json
from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.world import World
from tests.conftest import PASSWORD, png_bytes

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
        "read the annotations": ("GET", f"/api/images/{iid}/annotations", {}),
        "overwrite the annotations": (
            "PUT",
            f"/api/images/{iid}/annotations",
            {"json": []},
        ),
        "export the project": ("GET", f"/api/projects/{pid}/export?format=coco", {}),
        "add a class": (
            "POST",
            f"/api/projects/{pid}/classes",
            {"json": {"name": "x"}},
        ),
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
