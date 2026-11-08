"""Traceability matrix: requirement -> story -> endpoint -> scenario -> test -> code."""

from __future__ import annotations

import ast
import csv
import fnmatch
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from docgen.common import BANNER, DocgenError, cell
from docgen.gherkin import Feature, valid_req_id

_TS_TEST = re.compile(
    r"""\b(?:it|test|Scenario)(?:\.each\([^)]*\))?\(\s*(["'`])(.+?)\1"""
)
_HTTP = ("get", "put", "post", "delete", "patch")


@dataclass(frozen=True)
class Requirement:
    id: str
    title: str
    story: str
    functional: bool
    operations: tuple[str, ...]
    tests: tuple[str, ...]
    code: tuple[str, ...]


@dataclass
class Row:
    req: Requirement
    scenarios: list[str] = field(default_factory=list)
    endpoints: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)


def load_requirements(path: Path) -> list[Requirement]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    out: list[Requirement] = []
    for item in data["requirements"]:
        out.append(
            Requirement(
                id=item["id"],
                title=item["title"],
                story=item["story"],
                functional=item.get("kind", "functional") == "functional",
                operations=tuple(item.get("operations", [])),
                tests=tuple(item.get("tests", [])),
                code=tuple(item.get("code", [])),
            )
        )
    return out


def operations(spec: dict[str, Any]) -> dict[str, str]:
    """operationId -> 'METHOD /path'."""
    ops: dict[str, str] = {}
    for path, item in spec["paths"].items():
        for method, op in item.items():
            if method in _HTTP:
                ops[op["operationId"]] = f"{method.upper()} {path}"
    return ops


def list_tests(path: Path) -> list[str]:
    """Test names defined in a pytest (.py) or vitest (.ts/.tsx) file, in source order."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        return [
            n.name
            for n in ast.walk(ast.parse(text))
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
            and n.name.startswith("test_")
        ]
    return [m.group(2) for m in _TS_TEST.finditer(text)]


def _resolve_tests(root: Path, req: Requirement, problems: list[str]) -> list[str]:
    found: list[str] = []
    for entry in req.tests:
        rel, _, pattern = entry.partition("::")
        file = root / rel
        if not file.is_file():
            problems.append(f"{req.id}: test file {rel} does not exist")
            continue
        names = list_tests(file)
        if not pattern:
            found.append(f"{rel} ({len(names)} tests)")
            continue
        hits = [n for n in names if fnmatch.fnmatchcase(n, pattern)]
        if not hits:
            problems.append(f"{req.id}: no test in {rel} matches '{pattern}'")
        found.extend(f"{rel}::{n}" for n in hits)
    return found


def build_rows(
    root: Path,
    reqs: list[Requirement],
    features: list[Feature],
    spec: dict[str, Any],
) -> tuple[list[Row], list[str]]:
    """Resolve links and collect every traceability problem."""
    problems: list[str] = []
    ops = operations(spec)
    known = {r.id for r in reqs}
    seen: set[str] = set()
    for r in reqs:
        if not valid_req_id(r.id):
            problems.append(f"{r.id}: malformed requirement id")
        if r.id in seen:
            problems.append(f"{r.id}: duplicate requirement id")
        seen.add(r.id)

    by_req: dict[str, list[str]] = {r.id: [] for r in reqs}
    for f in features:
        for s in f.scenarios:
            ids = tuple(dict.fromkeys(f.reqs + s.reqs))
            if not ids:
                problems.append(
                    f"{f.path}:{s.line} scenario '{s.name}' has no '# REQ:' tag"
                )
            for i in ids:
                if i not in known:
                    problems.append(
                        f"{f.path}:{s.line} scenario '{s.name}' cites unknown {i}"
                    )
                else:
                    by_req[i].append(f"{f.path}:{s.line} {s.name}")

    covered_ops: set[str] = set()
    rows: list[Row] = []
    for r in reqs:
        row = Row(r, scenarios=by_req[r.id])
        for op in r.operations:
            if op not in ops:
                problems.append(f"{r.id}: unknown operation_id '{op}'")
            else:
                covered_ops.add(op)
                row.endpoints.append(f"{op} ({ops[op]})")
        row.tests = _resolve_tests(root, r, problems)
        for c in r.code:
            if not (root / c).exists():
                problems.append(f"{r.id}: code path {c} does not exist")
        if r.functional and not row.scenarios:
            problems.append(f"{r.id}: functional requirement has no BDD scenario")
        if not row.scenarios and not row.tests:
            problems.append(f"{r.id}: no scenario and no automated test")
        rows.append(row)
    for op in sorted(set(ops) - covered_ops):
        problems.append(f"endpoint {ops[op]} ({op}) is not traced to any requirement")
    return rows, problems


def render_markdown(
    rows: list[Row], features: list[Feature], ops: dict[str, str]
) -> str:
    n_sc = sum(len(f.scenarios) for f in features)
    traced = sum(1 for f in features for s in f.scenarios if f.reqs or s.reqs)
    covered_ops = {o for r in rows for o in r.req.operations}
    out = [
        BANNER.format(
            src="docs/requirements.yml, *.feature files, backend/openapi.json"
        )
    ]
    out += [
        "# Traceability matrix\n",
        "Requirement -> user story -> API operation -> BDD scenario -> automated test -> code.",
        "Requirements live in `docs/requirements.yml`; scenarios link with `# REQ: REQ-...` "
        "comments in the `.feature` files. `scripts/gen-docs.sh` fails when a requirement has "
        "no scenario or test, or when a scenario or endpoint is untraced.\n",
        "## Coverage\n",
        "| Measure | Count |",
        "|---|---|",
        f"| Requirements | {len(rows)} |",
        f"| Requirements with a scenario | {sum(1 for r in rows if r.scenarios)} / {len(rows)} |",
        f"| Requirements with explicit automated tests | {sum(1 for r in rows if r.tests)} / {len(rows)} |",
        f"| Scenarios traced to a requirement | {traced} / {n_sc} |",
        f"| API operations traced to a requirement | {len(covered_ops)} / {len(ops)} |",
        "",
        "## Matrix\n",
        "| Requirement | User story | Endpoints | Scenarios | Automated tests | Code |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            "| "
            + " | ".join(
                [
                    f"**{r.req.id}** {cell(r.req.title)}",
                    cell(r.req.story),
                    "<br>".join(f"`{cell(e)}`" for e in r.endpoints) or "-",
                    "<br>".join(cell(s) for s in r.scenarios) or "-",
                    "<br>".join(f"`{cell(t)}`" for t in r.tests) or "-",
                    "<br>".join(f"`{c}`" for c in r.req.code) or "-",
                ]
            )
            + " |"
        )
    out += ["", "## Scenario index\n", "| Scenario | Requirements |", "|---|---|"]
    for f in features:
        for s in f.scenarios:
            ids = ", ".join(dict.fromkeys(f.reqs + s.reqs))
            out.append(f"| `{f.path}:{s.line}` {cell(s.name)} | {ids} |")
    out += [
        "",
        "## Endpoint index\n",
        "| Operation | Endpoint | Requirements |",
        "|---|---|---|",
    ]
    for op, ep in sorted(ops.items(), key=lambda kv: kv[1].split(" ", 1)[1] + kv[1]):
        ids = ", ".join(r.req.id for r in rows if op in r.req.operations)
        out.append(f"| `{op}` | `{cell(ep)}` | {ids} |")
    return "\n".join(out) + "\n"


def render_csv(rows: list[Row], root: Path) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "requirement_id",
            "title",
            "user_story",
            "endpoints",
            "scenarios",
            "tests",
            "code",
        ]
    )
    for r in rows:
        names = []
        for entry in r.req.tests:
            rel, _, pattern = entry.partition("::")
            if pattern:
                names += [
                    f"{rel}::{n}"
                    for n in list_tests(root / rel)
                    if fnmatch.fnmatchcase(n, pattern)
                ]
            else:
                names += [f"{rel}::{n}" for n in list_tests(root / rel)]
        w.writerow(
            [
                r.req.id,
                r.req.title,
                r.req.story,
                "; ".join(r.endpoints),
                "; ".join(r.scenarios),
                "; ".join(names),
                "; ".join(r.req.code),
            ]
        )
    return buf.getvalue()


def generate(root: Path) -> dict[str, str]:
    reqs = load_requirements(root / "docs" / "requirements.yml")
    from docgen.gherkin import load_all

    features = load_all(root)
    spec = json.loads((root / "backend" / "openapi.json").read_text(encoding="utf-8"))
    rows, problems = build_rows(root, reqs, features, spec)
    if problems:
        raise DocgenError(problems)
    return {
        "docs/traceability-matrix.md": render_markdown(
            rows, features, operations(spec)
        ),
        "docs/traceability-matrix.csv": render_csv(rows, root),
    }
