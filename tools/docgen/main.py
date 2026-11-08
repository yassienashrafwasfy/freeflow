"""Entry point: ``python -m docgen [--check]`` (use scripts/gen-docs.sh)."""

from __future__ import annotations

import difflib
import sys
from collections.abc import Callable
from pathlib import Path

from docgen import bddviz, dbdoc, monitoring, trace
from docgen.common import GENERATED, ROOT, DocgenError

_GENERATORS: tuple[Callable[[Path], dict[str, str]], ...] = (
    dbdoc.generate,
    trace.generate,
    monitoring.generate,
    bddviz.generate,
)


def build(root: Path) -> dict[str, str]:
    """All generated files as {relative path: content}. Raises DocgenError."""
    files: dict[str, str] = {}
    for gen in _GENERATORS:
        files.update(gen(root))
    missing = set(GENERATED) ^ set(files)
    if missing:
        raise DocgenError([f"generator output mismatch: {sorted(missing)}"])
    index = root / "docs" / "README.md"
    text = index.read_text(encoding="utf-8") if index.exists() else ""
    unlinked = [p for p in GENERATED if Path(p).name not in text]
    if unlinked:
        raise DocgenError([f"docs/README.md does not link {p}" for p in unlinked])
    return files


def stale(root: Path, files: dict[str, str]) -> list[str]:
    out: list[str] = []
    for rel, content in files.items():
        path = root / rel
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        if current != content:
            diff = difflib.unified_diff(
                current.splitlines(),
                content.splitlines(),
                rel,
                f"{rel} (regenerated)",
                lineterm="",
            )
            out.append("\n".join(list(diff)[:20]) or f"{rel}: missing")
    return out


def main(argv: list[str], root: Path = ROOT) -> int:
    if "-h" in argv or "--help" in argv or set(argv) - {"--check"}:
        print("usage: gen-docs.sh [--check]", file=sys.stderr)
        return 0 if ("-h" in argv or "--help" in argv) else 2
    try:
        files = build(root)
    except DocgenError as exc:
        print("docgen: problems found:", file=sys.stderr)
        for p in exc.problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    if "--check" in argv:
        diffs = stale(root, files)
        if diffs:
            print("\n".join(diffs), file=sys.stderr)
            print(
                "\ndocs are stale: run scripts/gen-docs.sh and commit docs/",
                file=sys.stderr,
            )
            return 1
        print("docs are up to date")
        return 0
    for rel, content in files.items():
        (root / rel).write_text(content, encoding="utf-8")
        print(f"wrote {rel}")
    return 0
