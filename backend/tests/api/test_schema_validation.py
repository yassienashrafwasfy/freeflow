import httpx
import pytest
from pydantic import ValidationError

from freeflow import schemas
from tests.api.test_images_api import setup_project, upload

PW = "pw-12345678"


def _loc(r: httpx.Response) -> list[object]:
    loc: list[object] = r.json()["detail"][0]["loc"]
    return loc


# --- email ----------------------------------------------------------------


@pytest.mark.parametrize(
    "email",
    ["a@b", "a b@c.co", "a@b .co", "@b.co", "a@", "plain", "a@@b.co", "", " "],
)
async def test_invalid_emails_rejected(client: httpx.AsyncClient, email: str) -> None:
    r = await client.post("/api/auth/register", json={"email": email, "password": PW})
    assert r.status_code == 422
    assert _loc(r) == ["body", "email"]


async def test_valid_email_and_normalisation(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/auth/register", json={"email": "a@b.co", "password": PW}
    )
    assert (r.status_code, r.json()["email"]) == (201, "a@b.co")
    r = await client.post(
        "/api/auth/login", json={"email": "  A@B.CO ", "password": PW}
    )
    assert r.status_code == 200


async def test_email_local_part_lowercased_and_stripped(
    client: httpx.AsyncClient,
) -> None:
    r = await client.post(
        "/api/auth/register", json={"email": " Mixed.Case@Example.COM ", "password": PW}
    )
    assert (r.status_code, r.json()["email"]) == (201, "mixed.case@example.com")


async def test_unicode_email_accepted(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/auth/register", json={"email": "jörg@exämple.de", "password": PW}
    )
    assert r.status_code == 201
    assert r.json()["email"] == "jörg@exämple.de"
    login = await client.post(
        "/api/auth/login", json={"email": "JÖRG@exämple.de", "password": PW}
    )
    assert login.status_code == 200


# --- extra fields / whitespace -------------------------------------------------


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/api/auth/register", {"email": "a@b.co", "password": PW, "admin": True}),
        ("/api/auth/login", {"email": "a@b.co", "password": PW, "x": 1}),
    ],
)
async def test_unknown_fields_rejected_public(
    client: httpx.AsyncClient, url: str, body: dict[str, object]
) -> None:
    r = await client.post(url, json=body)
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "extra_forbidden"


async def test_unknown_fields_rejected_authenticated(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    r = await client.post("/api/projects", json={"name": "p", "x": 1}, headers=auth)
    assert (r.status_code, r.json()["detail"][0]["type"]) == (422, "extra_forbidden")
    pid, cid = await setup_project(client, auth)
    r = await client.post(
        f"/api/projects/{pid}/classes", json={"name": "c", "z": 1}, headers=auth
    )
    assert (r.status_code, r.json()["detail"][0]["type"]) == (422, "extra_forbidden")
    img = (await upload(client, auth, pid))[0]
    box = {"class_id": cid, "x": 1, "y": 1, "w": 5, "h": 5, "extra": 1}
    r = await client.put(
        f"/api/images/{img['id']}/annotations", json=[box], headers=auth
    )
    assert (r.status_code, r.json()["detail"][0]["type"]) == (422, "extra_forbidden")


async def test_names_are_stripped(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    r = await client.post("/api/projects", json={"name": "  pets  "}, headers=auth)
    assert (r.status_code, r.json()["name"]) == (201, "pets")
    r = await client.post("/api/projects", json={"name": "   "}, headers=auth)
    assert r.status_code == 422
    pid = int((await client.get("/api/projects", headers=auth)).json()[0]["id"])
    r = await client.post(
        f"/api/projects/{pid}/classes", json={"name": " cat "}, headers=auth
    )
    assert (r.status_code, r.json()["name"]) == (201, "cat")
    r = await client.post(
        f"/api/projects/{pid}/classes", json={"name": "\t"}, headers=auth
    )
    assert r.status_code == 422


# --- annotation boxes ---------------------------------------------------------


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"w": 0}, "w"),
        ({"h": 0}, "h"),
        ({"w": -1}, "w"),
        ({"h": -0.5}, "h"),
        ({"class_id": -1}, "class_id"),
    ],
)
async def test_bad_box_rejected_by_schema(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    patch: dict[str, float],
    field: str,
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    box = {"class_id": cid, "x": 1, "y": 1, "w": 5, "h": 5, **patch}
    r = await client.put(
        f"/api/images/{img['id']}/annotations", json=[box], headers=auth
    )
    assert r.status_code == 422
    assert _loc(r) == ["body", 0, field]


@pytest.mark.parametrize("field", ["x", "y", "w", "h"])
@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity"])
async def test_non_finite_numbers_rejected(
    client: httpx.AsyncClient, auth: dict[str, str], field: str, raw: str
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    values = {"x": "1", "y": "1", "w": "5", "h": "5", field: raw}
    box = ", ".join(f'"{k}": {v}' for k, v in values.items())
    r = await client.put(
        f"/api/images/{img['id']}/annotations",
        content=f'[{{"class_id": {cid}, {box}}}]',
        headers={**auth, "content-type": "application/json"},
    )
    assert r.status_code == 422
    assert _loc(r) == ["body", 0, field]


def test_annotation_schema_direct() -> None:
    schemas.AnnotationIn(class_id=0, x=-5, y=-5, w=1e-9, h=1)
    base: dict[str, float] = {"class_id": 1, "x": 0, "y": 0, "w": 1, "h": 1}
    for bad in (
        {"w": float("nan")},
        {"x": float("inf")},
        {"h": 0},
        {"class_id": -1},
    ):
        with pytest.raises(ValidationError):
            schemas.AnnotationIn.model_validate({**base, **bad})


async def test_box_count_cap(client: httpx.AsyncClient, auth: dict[str, str]) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    url = f"/api/images/{img['id']}/annotations"
    box = {"class_id": cid, "x": 0, "y": 0, "w": 1, "h": 1}
    ok = await client.put(url, json=[box] * 5000, headers=auth)
    assert (ok.status_code, len(ok.json())) == (200, 5000)
    r = await client.put(url, json=[box] * 5001, headers=auth)
    assert r.status_code == 422
    d = r.json()["detail"][0]
    assert (d["type"], d["loc"]) == ("too_long", ["body"])
    assert len((await client.get(url, headers=auth)).json()) == 5000


async def test_image_bound_checks_stay_422_with_string_detail(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    url = f"/api/images/{img['id']}/annotations"
    outside = {"class_id": cid, "x": 500, "y": 500, "w": 10, "h": 10}
    r = await client.put(url, json=[outside], headers=auth)
    assert (r.status_code, r.json()) == (422, {"detail": "box lies outside the image"})
    unknown = {"class_id": 99999, "x": 1, "y": 1, "w": 5, "h": 5}
    r = await client.put(url, json=[unknown], headers=auth)
    assert (r.status_code, r.json()) == (422, {"detail": "unknown class_id 99999"})


# --- healthz ----------------------------------------------------------------------


async def test_healthz_in_openapi_with_model(client: httpx.AsyncClient) -> None:
    spec = (await client.get("/openapi.json")).json()
    op = spec["paths"]["/healthz"]["get"]
    assert op["tags"] == ["ops"]
    ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/HealthOut")
    assert spec["components"]["schemas"]["HealthOut"]["required"] == ["status"]


# --- regressions found by schemathesis: unserialisable echoed input ------------


@pytest.mark.parametrize(
    ("content", "ctype"),
    [
        (b'{"email": "a@b.co", "password": "pw-12345678"}', "text/plain"),
        (b"\xff\xfe\x00", "application/octet-stream"),
    ],
)
async def test_non_json_body_is_422_not_500(
    client: httpx.AsyncClient, content: bytes, ctype: str
) -> None:
    r = await client.post(
        "/api/auth/register", content=content, headers={"content-type": ctype}
    )
    assert r.status_code == 422
    assert isinstance(r.json()["detail"][0]["input"], str)


def test_json_safe_stringifies_exotic_ctx_values() -> None:
    from freeflow.main import _json_safe

    err = {"type": "x", "ctx": {"error": ValueError("boom"), "n": 1}}
    assert _json_safe(err)["ctx"] == {"error": "boom", "n": 1}


# --- regressions found by schemathesis: NUL bytes / int32 ids -----------------


@pytest.mark.parametrize("path", ["/api/projects", "/api/projects/{pid}/classes"])
async def test_nul_in_names_is_422_not_500(
    client: httpx.AsyncClient, auth: dict[str, str], path: str
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await client.post(path.format(pid=pid), json={"name": "a\x00b"}, headers=auth)
    assert r.status_code == 422
    assert _loc(r) == ["body", "name"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/projects/{n}/classes",
        "/api/projects/{n}/images",
        "/api/projects/{n}/export?format=coco",
        "/api/images/{n}/content",
        "/api/images/{n}/annotations",
    ],
)
async def test_ids_beyond_int32_are_422_not_500(
    client: httpx.AsyncClient, auth: dict[str, str], path: str
) -> None:
    r = await client.get(path.format(n=2**63), headers=auth)
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "less_than_equal"


async def test_empty_upload_is_422(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await client.post(f"/api/projects/{pid}/images", files=[], headers=auth)
    assert r.status_code == 422
