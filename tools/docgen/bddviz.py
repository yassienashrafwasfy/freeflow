"""docs/bdd-diagram.md: Mermaid diagrams derived from every .feature file."""

from __future__ import annotations

import re
from pathlib import Path

from docgen.common import BANNER, TEMPLATES
from docgen.gherkin import Feature, Scenario, Step, load_all


def _clean(text: str, limit: int = 70) -> str:
    """Conservative Mermaid label: no quotes, brackets, pipes, angle brackets."""
    out = re.sub(r"[\"'`<>\[\]{}()|#;&\\]", " ", text)
    out = re.sub(r"\s+", " ", out).strip()
    return out if len(out) <= limit else out[: limit - 3].rstrip() + "..."


def _summary(steps: list[Step], keyword: str) -> str | None:
    texts = [s.text for s in steps if s.keyword == keyword]
    if not texts:
        return None
    extra = f" (+{len(texts) - 1} more)" if len(texts) > 1 else ""
    return f"{keyword}: {_clean(texts[0])}{extra}"


def _scenario_lines(fi: int, si: int, sc: Scenario, bg: list[Step]) -> list[str]:
    sid = f"s{fi}_{si}"
    label = _clean(sc.name, 60) + (" (outline)" if sc.outline else "")
    lines = [f'    F{fi} --> {sid}["{label}"]']
    prev = sid
    for kw in ("Given", "When", "Then"):
        text = _summary([*bg, *sc.steps] if kw == "Given" else sc.steps, kw)
        if text is None:
            continue
        nid = f"{sid}{kw[0].lower()}"
        lines.append(f'    {prev} --> {nid}["{text}"]')
        prev = nid
    return lines


def feature_chart(fi: int, feat: Feature) -> str:
    lines = ["flowchart LR", f'    F{fi}(["{_clean(feat.name, 50)}"])']
    for si, sc in enumerate(feat.scenarios, start=1):
        lines += _scenario_lines(fi, si, sc, feat.background)
    return "\n".join(lines)


def generate(root: Path) -> dict[str, str]:
    features = load_all(root)
    journey = (TEMPLATES / "journey.mmd").read_text(encoding="utf-8").strip()
    seq = (TEMPLATES / "autosave-sequence.mmd").read_text(encoding="utf-8").strip()
    out = [BANNER.format(src="all .feature files and tools/docgen/templates/*.mmd")]
    out += [
        "# Behaviour diagrams\n",
        "## Main user journey\n",
        "Curated (`tools/docgen/templates/journey.mmd`).\n",
        "```mermaid",
        journey,
        "```\n",
        "## Autosave and labeling flow\n",
        "Curated (`tools/docgen/templates/autosave-sequence.mmd`).\n",
        "```mermaid",
        seq,
        "```\n",
        "## Features\n",
        "One diagram per `.feature` file: feature, then each scenario with its first "
        "Given (background steps included), When and Then. Counts show further steps "
        "of the same kind.\n",
    ]
    for fi, feat in enumerate(features, start=1):
        out += [
            f"### {feat.name} (`{feat.path}`)\n",
            f"{len(feat.scenarios)} scenarios.\n",
            "```mermaid",
            feature_chart(fi, feat),
            "```\n",
        ]
    return {"docs/bdd-diagram.md": "\n".join(out).rstrip() + "\n"}
