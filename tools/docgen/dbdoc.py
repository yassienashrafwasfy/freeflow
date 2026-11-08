"""docs/db-design.md from the SQLAlchemy metadata in backend/src/freeflow/db.py."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import Column, ForeignKey, Table, UniqueConstraint
from sqlalchemy.dialects.postgresql.base import PGDialect

from docgen.common import BANNER, TEMPLATES, DocgenError, cell

_ER_TYPES = {"INTEGER": "int", "FLOAT": "float", "VARCHAR": "string"}


def _names(cols: Iterable[Column[Any]]) -> list[str]:
    return [c.name for c in cols]


def _sql_type(col: Column[Any]) -> str:
    return str(col.type.compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]


def _er_type(col: Column[Any]) -> str:
    return _ER_TYPES.get(_sql_type(col).split("(")[0], "string")


def _fk_text(fk: ForeignKey) -> str:
    return f"{fk.column.table.name}.{fk.column.name} ON DELETE {fk.ondelete or 'NO ACTION'}"


def _leading(table: Table) -> dict[str, list[str]]:
    """column -> constraints/indexes whose first column it is (FK lookup support)."""
    out: dict[str, list[str]] = {}
    for idx in table.indexes:
        out.setdefault(_names(idx.columns)[0], []).append(idx.name or "?")
    for con in table.constraints:
        if isinstance(con, UniqueConstraint):
            out.setdefault(_names(con.columns)[0], []).append(
                "UNIQUE(" + ", ".join(_names(con.columns)) + ")"
            )
    for pk in table.primary_key.columns:
        out.setdefault(pk.name, []).append("PRIMARY KEY")
    return out


def generate(root: Path) -> dict[str, str]:
    from freeflow.db import Base

    notes: dict[str, Any] = yaml.safe_load(
        (TEMPLATES / "db_notes.yml").read_text(encoding="utf-8")
    )
    tables = list(Base.metadata.sorted_tables)
    problems: list[str] = []
    for t in tables:
        if t.name not in notes["tables"]:
            problems.append(
                f"table '{t.name}' has no description in templates/db_notes.yml"
            )
        for idx in t.indexes:
            if idx.name not in notes["indexes"]:
                problems.append(
                    f"index '{idx.name}' has no purpose in templates/db_notes.yml"
                )
    names = {t.name for t in tables} | {i.name for t in tables for i in t.indexes}
    for key in [*notes["tables"], *notes["indexes"]]:
        if key not in names:
            problems.append(
                f"templates/db_notes.yml documents '{key}' which is not in the schema"
            )
    if problems:
        raise DocgenError(problems)

    out = [BANNER.format(src="backend/src/freeflow/db.py (SQLAlchemy metadata)")]
    out += [
        "# Database design\n",
        "PostgreSQL 16, schema created by `Base.metadata.create_all` at app start-up "
        "(no Alembic; see `backend/perf/QUERIES.md` for the migration recipe when an "
        "index changes). Index rationale comes from the EXPLAIN work recorded in "
        "`backend/perf/QUERIES.md`.\n",
        "## Entity-relationship diagram\n",
        "```mermaid",
        "erDiagram",
    ]
    for t in tables:
        for col in t.columns:
            for fk in col.foreign_keys:
                out.append(
                    f'    {fk.column.table.name} ||--o{{ {t.name} : "{col.name} ({fk.ondelete})"'
                )
    for t in tables:
        out.append(f"    {t.name} {{")
        uniques = {
            c
            for con in t.constraints
            if isinstance(con, UniqueConstraint) and len(con.columns) == 1
            for c in _names(con.columns)
        }
        uniques |= {c.name for c in t.columns if c.unique}
        for col in t.columns:
            marks = ["PK"] if col.primary_key else []
            if col.foreign_keys:
                marks.append("FK")
            if col.name in uniques:
                marks.append("UK")
            out.append(
                f"        {_er_type(col)} {col.name} {', '.join(marks)}".rstrip()
            )
        out.append("    }")
    out += ["```", "", "## Tables\n"]
    for t in tables:
        lead = _leading(t)
        out += [f"### `{t.name}`\n", notes["tables"][t.name].strip() + "\n"]
        out += [
            "| Column | Type | Null | Key | References / ON DELETE | Lookup covered by |",
            "|---|---|---|---|---|---|",
        ]
        for col in t.columns:
            keys = []
            if col.primary_key:
                keys.append("PK")
            if col.unique:
                keys.append("UNIQUE")
            fks = "; ".join(_fk_text(fk) for fk in col.foreign_keys) or "-"
            covered = (
                ", ".join(sorted(lead.get(col.name, []))) if col.foreign_keys else "-"
            )
            out.append(
                f"| `{col.name}` | `{_sql_type(col)}` | {'yes' if col.nullable else 'no'} "
                f"| {', '.join(keys) or '-'} | {cell(fks)} | {cell(covered or 'NONE')} |"
            )
        out.append("")
        cons = {
            "UNIQUE (" + ", ".join(_names(c.columns)) + ")"
            for c in t.constraints
            if isinstance(c, UniqueConstraint)
        }
        cons |= {f"UNIQUE ({c.name})" for c in t.columns if c.unique}
        if cons:
            out += ["Constraints: " + "; ".join(f"`{c}`" for c in sorted(cons)) + "\n"]
    out += [
        "## Indexes\n",
        "Primary-key and UNIQUE constraints also create indexes implicitly; the table lists "
        "the explicitly declared ones.\n",
        "| Index | Table | Columns | Unique | Purpose |",
        "|---|---|---|---|---|",
    ]
    for t in tables:
        for idx in sorted(t.indexes, key=lambda i: i.name or ""):
            out.append(
                f"| `{idx.name}` | `{t.name}` | {', '.join(f'`{c}`' for c in _names(idx.columns))} "
                f"| {'yes' if idx.unique else 'no'} | {cell(notes['indexes'][idx.name].strip())} |"
            )
    out += [
        "",
        "## Delete behaviour\n",
        "All foreign keys use `ON DELETE CASCADE`: deleting a user removes their projects, "
        "classes, images and annotations; deleting a class removes the annotations that use "
        "it. Cascades run row-by-row in triggers, so batch very large deletions "
        "(see `backend/perf/QUERIES.md`). Image bytes live in S3/MinIO, not in the database; "
        "`images.storage_key` points at the object.",
    ]
    return {"docs/db-design.md": "\n".join(out) + "\n"}
