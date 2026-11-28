"""The worker service in docker-compose.yml is hardened like the app."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from freeflow.config import Settings

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def services() -> dict[str, Any]:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))
    out: dict[str, Any] = compose["services"]
    return out


def test_the_worker_runs_the_worker_module_from_the_app_image(
    services: dict[str, Any],
) -> None:
    worker, app = services["worker"], services["app"]
    assert worker["entrypoint"] == ["python", "-m", "freeflow.worker"]
    assert worker["build"] == app["build"]  # same image, so the same pinned deps


def test_the_worker_has_the_hardening_of_the_app(services: dict[str, Any]) -> None:
    worker, app = services["worker"], services["app"]
    for key in ("read_only", "tmpfs", "user", "security_opt", "cap_drop"):
        assert worker[key] == app[key], key
    assert worker["user"] == "10001:10001"
    assert worker["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in worker["security_opt"]


def test_the_worker_publishes_nothing_and_is_only_on_the_internal_network(
    services: dict[str, Any],
) -> None:
    worker = services["worker"]
    assert "ports" not in worker and "expose" not in worker
    assert worker["networks"] == ["internal"]


def test_the_worker_has_resource_limits_and_waits_for_the_app(
    services: dict[str, Any],
) -> None:
    worker = services["worker"]
    assert worker["mem_limit"] and worker["cpus"] and worker["pids_limit"]
    assert set(worker["depends_on"]) == {"app", "db", "minio"}
    conditions = {c["condition"] for c in worker["depends_on"].values()}
    assert conditions == {"service_healthy"}


def test_the_worker_healthcheck_watches_the_file_the_worker_touches(
    services: dict[str, Any],
) -> None:
    test = " ".join(services["worker"]["healthcheck"]["test"])
    assert Settings.model_fields["worker_alive_file"].default in test
    assert "8000" not in test  # not the app's http check


def test_the_worker_gets_the_same_settings_as_the_app_and_a_writable_home(
    services: dict[str, Any],
) -> None:
    env, app_env = services["worker"]["environment"], services["app"]["environment"]
    assert {k: env[k] for k in app_env} == app_env
    # HOME and the cache dir must sit on a tmpfs: the root filesystem is read-only
    assert env["HOME"] == env["XDG_CACHE_HOME"]
    assert env["HOME"] in services["worker"]["tmpfs"]
    assert env["NO_ALBUMENTATIONS_UPDATE"] == "1"


def test_the_image_never_checks_for_albumentations_updates() -> None:
    assert "NO_ALBUMENTATIONS_UPDATE=1" in (ROOT / "Dockerfile").read_text("utf-8")
