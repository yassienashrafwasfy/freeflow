"""Tiny Gherkin reader: features, scenarios, steps and ``# REQ:`` traceability comments."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_KEYWORDS = ("Given", "When", "Then", "And", "But", "*")
_REQ = re.compile(r"^#\s*REQ:\s*(.+)$")
_REQ_ID = re.compile(r"^REQ-[A-Z]+-\d{3}$")


@dataclass(frozen=True)
class Step:
    keyword: str  # Given / When / Then (And/But resolved to the previous keyword)
    text: str


@dataclass
class Scenario:
    name: str
    outline: bool
    line: int
    reqs: tuple[str, ...]
    steps: list[Step] = field(default_factory=list)


@dataclass
class Feature:
    path: str
    name: str
    reqs: tuple[str, ...]
    background: list[Step] = field(default_factory=list)
    scenarios: list[Scenario] = field(default_factory=list)


def _req_ids(raw: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in raw.split(",") if p.strip())


def parse(path: str, text: str) -> Feature:
    """Parse one .feature file. ``# REQ: A, B`` applies to the next Feature/Scenario."""
    feature = Feature(path=path, name="", reqs=())
    pending: tuple[str, ...] = ()
    target: list[Step] | None = None
    last_kw = "Given"
    in_doc = False
    in_examples = False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if line == '"""':
            in_doc = not in_doc
            continue
        if in_doc or not line:
            continue
        m = _REQ.match(line)
        if m:
            pending = pending + _req_ids(m.group(1))
            continue
        if line.startswith(("#", "@", "|")):
            continue
        if line.startswith("Feature:"):
            feature.name = line.split(":", 1)[1].strip()
            feature.reqs, pending = pending, ()
            continue
        if line.startswith("Background:"):
            target, in_examples = feature.background, False
            continue
        sm = re.match(r"^(Scenario Outline|Scenario):\s*(.*)$", line)
        if sm:
            scenario = Scenario(
                sm.group(2), sm.group(1) == "Scenario Outline", lineno, pending
            )
            pending = ()
            feature.scenarios.append(scenario)
            target, in_examples = scenario.steps, False
            continue
        if line.startswith("Examples:"):
            in_examples = True
            continue
        word = line.split(" ", 1)[0]
        if target is not None and not in_examples and word in _KEYWORDS:
            if word not in ("And", "But", "*"):
                last_kw = word
            target.append(Step(last_kw, line.split(" ", 1)[1].strip()))
    return feature


def load_all(root: Path) -> list[Feature]:
    """Every backend and frontend feature file, sorted by path."""
    backend = root.glob("backend/tests/bdd/features/*.feature")
    frontend = root.glob("frontend/tests/features/*.feature")
    paths = sorted([*backend, *frontend])
    return [
        parse(str(p.relative_to(root)), p.read_text(encoding="utf-8")) for p in paths
    ]


def valid_req_id(value: str) -> bool:
    return bool(_REQ_ID.match(value))
