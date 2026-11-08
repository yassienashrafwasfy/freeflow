"""Per-statement SQL profile of the API against ``freeflow_perf``.

Run (capped):  ../scripts/profile.sh uv run python -m perf.profile_sql --out perf/results/sql-before.json
Captures every statement via ``before_cursor_execute``, times the endpoint
(p50/p95 over N calls) and runs ``EXPLAIN (ANALYZE, BUFFERS)`` on each distinct
statement (inside a rolled-back transaction, so writes leave no trace).
``--sync-indexes`` first creates any model index missing from the existing DB.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import resource
import statistics
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from sqlalchemy import event

from freeflow.config import Settings
from freeflow.db import Base
from freeflow.main import create_app
from freeflow.storage import MemoryStorage
from perf.seed import PERF_DB, PERF_URL, PG, seed


class _Blank(MemoryStorage):
    def get(self, key: str) -> bytes:
        return b"x"


Call = Callable[[httpx.AsyncClient], Awaitable[httpx.Response]]


async def _plan(conn: asyncpg.Connection, sql: str, args: tuple[Any, ...]) -> str:
    tr = conn.transaction()
    await tr.start()
    try:
        rows = await conn.fetch(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) {sql}", *args)
    finally:
        await tr.rollback()
    return "\n".join(r[0] for r in rows)


async def _timed(
    c: httpx.AsyncClient, call: Call, n: int
) -> tuple[float, float, httpx.Response]:
    ts, r = [], None
    for _ in range(n):
        t = time.perf_counter()
        r = await call(c)
        ts.append((time.perf_counter() - t) * 1000)
    assert r is not None and r.status_code < 400, r.text[:200]
    ts.sort()
    return statistics.median(ts), ts[max(0, int(len(ts) * 0.95) - 1)], r


async def run(out: Path, sync_indexes: bool, reps: int) -> None:
    await seed()
    app = create_app(Settings(database_url=PERF_URL), _Blank())
    async with app.router.lifespan_context(app):
        engine = app.state.db.engine
        if sync_indexes:
            async with engine.begin() as conn:
                for t in Base.metadata.sorted_tables:
                    for ix in t.indexes:
                        await conn.run_sync(
                            lambda sc, ix=ix: ix.create(sc, checkfirst=True)
                        )
        captured: list[tuple[str, tuple[Any, ...]]] = []

        def _on(conn: Any, cur: Any, stmt: str, params: Any, *a: Any) -> None:
            captured.append((stmt, tuple(params)))

        event.listen(engine.sync_engine, "before_cursor_execute", _on)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://perf"
        ) as c:
            r = await c.post(
                "/api/auth/login",
                json={"email": "user1@perf.com", "password": "pw-12345678"},
            )
            h = {"Authorization": f"Bearer {r.json()['access_token']}"}
            # user1 owns projects 1 (8000 imgs), 21, 41. Heavy image of project 1:
            heavy = (await c.get("/api/projects/1/images", headers=h)).json()
            image_id = max(heavy, key=lambda i: i["annotation_count"])["id"]
            cls = (await c.get("/api/projects/1/classes", headers=h)).json()
            boxes = [
                {"class_id": cls[0]["id"], "x": 10 + i, "y": 10, "w": 20, "h": 20}
                for i in range(50)
            ]
            tmp: dict[str, int] = {}

            async def mk_class(c: httpx.AsyncClient) -> httpx.Response:
                a = await c.post(
                    "/api/projects/41/classes",
                    json={"name": f"t{time.time_ns()}"},
                    headers=h,
                )
                b = await c.post(
                    "/api/projects/41/classes",
                    json={"name": f"u{time.time_ns()}"},
                    headers=h,
                )
                tmp["a"], tmp["b"] = a.json()["id"], b.json()["id"]
                return b

            await mk_class(c)  # warm
            endpoints: list[tuple[str, Call, int]] = [
                (
                    "me (auth lookup by id)",
                    lambda c: c.get("/api/auth/me", headers=h),
                    reps,
                ),
                (
                    "login (user by email)",
                    lambda c: c.post(
                        "/api/auth/login",
                        json={"email": "user1@perf.com", "password": "pw-12345678"},
                    ),
                    3,
                ),
                ("list_projects", lambda c: c.get("/api/projects", headers=h), reps),
                (
                    "list_classes (big project)",
                    lambda c: c.get("/api/projects/1/classes", headers=h),
                    reps,
                ),
                (
                    "list_images project 1 (8000 imgs)",
                    lambda c: c.get("/api/projects/1/images", headers=h),
                    reps,
                ),
                (
                    "list_images project 41 (small)",
                    lambda c: c.get("/api/projects/41/images", headers=h),
                    reps,
                ),
                (
                    "get_annotations (heavy image)",
                    lambda c: c.get(f"/api/images/{image_id}/annotations", headers=h),
                    reps,
                ),
                (
                    "put_annotations (50 boxes)",
                    lambda c: c.put(
                        f"/api/images/{image_id}/annotations", json=boxes, headers=h
                    ),
                    reps,
                ),
                (
                    "export coco project 41",
                    lambda c: c.get("/api/projects/41/export?format=coco", headers=h),
                    5,
                ),
            ]
            results: list[dict[str, Any]] = []
            for name, call, n in endpoints:
                captured.clear()
                p50, p95, _ = await _timed(c, call, n)
                stmts = list(dict.fromkeys(s for s, _ in captured))
                first = {s: p for s, p in reversed(captured)}
                results.append(
                    {
                        "endpoint": name,
                        "p50_ms": round(p50, 2),
                        "p95_ms": round(p95, 2),
                        "n_statements": len(stmts),
                        "_stmts": [(s, first[s]) for s in stmts],
                    }
                )
            # delete_class: create two classes, delete the first (shifts the second)
            captured.clear()
            await mk_class(c)
            captured.clear()
            ts = []
            for _ in range(10):
                await mk_class(c)
                captured.clear()
                t = time.perf_counter()
                d = await c.delete(f"/api/projects/41/classes/{tmp['a']}", headers=h)
                ts.append((time.perf_counter() - t) * 1000)
                assert d.status_code == 204
                await c.delete(f"/api/projects/41/classes/{tmp['b']}", headers=h)
            ts.sort()
            stmts = list(dict.fromkeys(s for s, _ in captured))
            results.append(
                {
                    "endpoint": "delete_class",
                    "p50_ms": round(statistics.median(ts), 2),
                    "p95_ms": round(ts[-1], 2),
                    "n_statements": len(stmts),
                    "_stmts": [(s, p) for s, p in captured],
                }
            )
        event.remove(engine.sync_engine, "before_cursor_execute", _on)

    conn = await asyncpg.connect(f"postgresql://{PG}/{PERF_DB}")
    try:
        for res in results:
            plans = []
            for stmt, params in res.pop("_stmts"):
                if (
                    stmt.lstrip()
                    .upper()
                    .startswith(
                        (
                            "CREATE",
                            "COMMIT",
                            "ROLLBACK",
                            "SELECT PG_CATALOG",
                            "SELECT 1",
                        )
                    )
                ):
                    continue
                try:
                    plans.append({"sql": stmt, "plan": await _plan(conn, stmt, params)})
                except Exception as e:
                    plans.append({"sql": stmt, "plan": f"ERR {e}"})
            res["plans"] = plans
        # FK cascades are invisible to the API's own plans: explain them directly.
        cascades = {
            "cascade: delete class (project 1)": "DELETE FROM label_classes WHERE id = (SELECT min(id) FROM label_classes WHERE project_id = 1)",
            "cascade: delete image (heaviest)": "DELETE FROM images WHERE id = (SELECT image_id FROM annotations GROUP BY image_id ORDER BY count(*) DESC LIMIT 1)",
            "cascade: delete project 2": "DELETE FROM projects WHERE id = 2",
            "cascade: delete user 2": "DELETE FROM users WHERE id = 2",
        }
        for name, sql in cascades.items():
            t = time.perf_counter()
            plan = await _plan(conn, sql, ())
            ms = (time.perf_counter() - t) * 1000
            results.append(
                {
                    "endpoint": name,
                    "p50_ms": round(ms, 2),
                    "p95_ms": round(ms, 2),
                    "n_statements": 1,
                    "plans": [{"sql": sql, "plan": plan}],
                }
            )
    finally:
        await conn.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    out.write_text(json.dumps({"peak_rss_mib": peak, "results": results}, indent=1))
    for r in results:
        print(
            f"{r['endpoint']:40} p50={r['p50_ms']:8.2f} p95={r['p95_ms']:8.2f} stmts={r['n_statements']}"
        )
    print("peak RSS MiB", peak)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--sync-indexes", action="store_true")
    ap.add_argument("--reps", type=int, default=15)
    a = ap.parse_args()
    asyncio.run(run(a.out, a.sync_indexes, a.reps))


if __name__ == "__main__":
    main()
