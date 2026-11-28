"""docs/monitoring-matrix.md: curated template with values derived from the repo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from docgen.common import BANNER, TEMPLATES, DocgenError, render


def _hc(service: dict[str, Any]) -> str:
    hc = service.get("healthcheck")
    if not hc:
        raise DocgenError(["compose service without a healthcheck"])
    parts = [f"every {hc['interval']}", f"{hc['retries']} retries"]
    if "timeout" in hc:
        parts.insert(1, f"timeout {hc['timeout']}")
    if "start_period" in hc:
        parts.append(f"start period {hc['start_period']}")
    return ", ".join(parts)


def generate(root: Path) -> dict[str, str]:
    from freeflow.config import Settings

    compose = yaml.safe_load((root / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    published = [p for s in services.values() for p in s.get("ports", [])]
    settings = Settings.model_fields
    values = {
        "app_hc": _hc(services["app"]),
        "db_hc": _hc(services["db"]),
        "minio_hc": _hc(services["minio"]),
        "worker_hc": _hc(services["worker"]),
        "job_visibility": str(settings["job_visibility_seconds"].default),
        "job_attempts": str(settings["job_max_attempts"].default),
        "pool_size": str(settings["db_pool_size"].default),
        "max_overflow": str(settings["db_max_overflow"].default),
        "pool_recycle": str(settings["db_pool_recycle"].default),
        "jwt_minutes": str(settings["jwt_expire_minutes"].default),
        "published_ports": ", ".join(f"`{p}`" for p in published) or "none",
    }
    body = render(
        (TEMPLATES / "monitoring-matrix.md").read_text(encoding="utf-8"), values
    )
    return {
        "docs/monitoring-matrix.md": BANNER.format(
            src="tools/docgen/templates/monitoring-matrix.md, docker-compose.yml, config.py"
        )
        + body
    }
