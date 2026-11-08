import httpx

CREDS = {"email": "x@y.co", "password": "pw-12345678"}


async def test_register_login_me(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/auth/register", json=CREDS)
    assert r.status_code == 201
    assert r.json()["email"] == "x@y.co"
    assert "password" not in r.text
    r = await client.post("/api/auth/login", json=CREDS)
    assert r.status_code == 200
    token = r.json()["access_token"]
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "x@y.co"


async def test_duplicate_registration_conflicts(client: httpx.AsyncClient) -> None:
    await client.post("/api/auth/register", json=CREDS)
    r = await client.post("/api/auth/register", json=CREDS)
    assert r.status_code == 409


async def test_wrong_password_rejected(client: httpx.AsyncClient) -> None:
    await client.post("/api/auth/register", json=CREDS)
    r = await client.post(
        "/api/auth/login", json={**CREDS, "password": "wrong-password"}
    )
    assert r.status_code == 401


async def test_unknown_user_rejected(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/auth/login", json=CREDS)
    assert r.status_code == 401


async def test_short_password_rejected(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/auth/register", json={"email": "x@y.co", "password": "short"}
    )
    assert r.status_code == 422


async def test_protected_routes_need_token(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/projects")).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert (await client.get("/api/projects", headers=bad)).status_code == 401
