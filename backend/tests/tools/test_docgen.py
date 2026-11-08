"""Tests for tools/docgen: determinism, freshness, traceability failure modes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from docgen import bddviz, dbdoc, gherkin, main, monitoring, trace
from docgen.common import GENERATED, ROOT, DocgenError, render

FEATURE = """\
# REQ: REQ-A-001
Feature: Demo
  Background:
    Given a thing
  Scenario: One
    Given a user "x"
    When I do <it>
    And I do more
    Then it works
  # REQ: REQ-B-001
  Scenario Outline: Two
    When I act
    Then ok
    Examples:
      | a |
      | 1 |
"""
SPEC: dict[str, Any] = {
    "paths": {
        "/a": {"get": {"operationId": "get_a"}},
        "/b": {"post": {"operationId": "post_b"}, "parameters": []},
    }
}


def _req(rid: str, **kw: Any) -> trace.Requirement:
    base: dict[str, Any] = {
        "id": rid,
        "title": "t",
        "story": "s",
        "functional": True,
        "operations": (),
        "tests": (),
        "code": (),
    }
    base.update(kw)
    return trace.Requirement(**base)


def _world(tmp_path: Path) -> tuple[Path, list[gherkin.Feature]]:
    (tmp_path / "test_x.py").write_text(
        "def test_one(): ...\nasync def test_two(): ...\n"
    )
    (tmp_path / "x.test.ts").write_text(
        "it('does a', () => {});\ntest(`does b`, () => {});\n"
    )
    return tmp_path, [gherkin.parse("f.feature", FEATURE)]


def test_gherkin_parse() -> None:
    f = gherkin.parse("f.feature", FEATURE)
    assert f.name == "Demo" and f.reqs == ("REQ-A-001",)
    assert [s.name for s in f.scenarios] == ["One", "Two"]
    assert f.scenarios[1].outline and f.scenarios[1].reqs == ("REQ-B-001",)
    assert [s.keyword for s in f.scenarios[0].steps] == [
        "Given",
        "When",
        "When",
        "Then",
    ]
    assert f.background[0].text == "a thing"
    assert gherkin.valid_req_id("REQ-AUTH-001") and not gherkin.valid_req_id("REQ-1")


def test_list_tests_python_and_ts(tmp_path: Path) -> None:
    root, _ = _world(tmp_path)
    assert trace.list_tests(root / "test_x.py") == ["test_one", "test_two"]
    assert trace.list_tests(root / "x.test.ts") == ["does a", "does b"]


def test_traceability_happy_path(tmp_path: Path) -> None:
    root, feats = _world(tmp_path)
    reqs = [
        _req("REQ-A-001", operations=("get_a",), tests=("test_x.py::test_o*",)),
        _req("REQ-B-001", operations=("post_b",), tests=("x.test.ts",)),
    ]
    rows, problems = trace.build_rows(root, reqs, feats, SPEC)
    assert problems == []
    assert rows[0].endpoints == ["get_a (GET /a)"]
    assert rows[1].tests == ["x.test.ts (2 tests)"]
    md = trace.render_markdown(rows, feats, trace.operations(SPEC))
    assert "| Scenarios traced to a requirement | 2 / 2 |" in md
    assert "REQ-A-001" in trace.render_csv(rows, root)


def test_requirement_without_scenario_or_test_fails(tmp_path: Path) -> None:
    root, feats = _world(tmp_path)
    reqs = [
        _req("REQ-A-001", operations=("get_a", "post_b"), tests=("test_x.py",)),
        _req("REQ-B-001"),
        _req("REQ-C-001"),
    ]
    _, problems = trace.build_rows(root, reqs, feats, SPEC)
    assert "REQ-C-001: functional requirement has no BDD scenario" in problems
    assert "REQ-C-001: no scenario and no automated test" in problems
    # a non-functional requirement may rely on tests alone
    nf = [_req("REQ-N-001", functional=False, tests=("test_x.py",))]
    _, problems = trace.build_rows(root, nf, [], {"paths": {}})
    assert problems == []


def test_untraced_scenario_and_unknown_ids(tmp_path: Path) -> None:
    root, _ = _world(tmp_path)
    untagged = gherkin.parse("g.feature", "Feature: G\n  Scenario: Loose\n    Then x\n")
    unknown = gherkin.parse(
        "h.feature", "# REQ: REQ-ZZ-999\nFeature: H\n  Scenario: S\n    Then x\n"
    )
    _, problems = trace.build_rows(
        root,
        [_req("REQ-A-001", tests=("test_x.py",))],
        [untagged, unknown],
        {"paths": {}},
    )
    assert any("Loose' has no '# REQ:' tag" in p for p in problems)
    assert any("cites unknown REQ-ZZ-999" in p for p in problems)


def test_untraced_endpoint_and_stale_references(tmp_path: Path) -> None:
    root, feats = _world(tmp_path)
    reqs = [
        _req(
            "REQ-A-001",
            operations=("nope",),
            tests=("test_x.py::test_missing", "gone.py", "x.test.ts::zzz*"),
            code=("missing/path.py",),
        ),
        _req("REQ-B-001", tests=("test_x.py",)),
        _req("REQ-B-001", tests=("test_x.py",)),
        _req("bad-id", tests=("test_x.py",)),
    ]
    _, problems = trace.build_rows(root, reqs, feats, SPEC)
    text = "\n".join(problems)
    for needle in (
        "endpoint GET /a (get_a) is not traced",
        "endpoint POST /b (post_b) is not traced",
        "unknown operation_id 'nope'",
        "no test in test_x.py matches 'test_missing'",
        "gone.py does not exist",
        "code path missing/path.py does not exist",
        "duplicate requirement id",
        "malformed requirement id",
    ):
        assert needle in text


def test_generate_raises_on_problems(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "backend").mkdir()
    (tmp_path / "docs" / "requirements.yml").write_text(
        "requirements:\n  - id: REQ-A-001\n    title: t\n    story: s\n"
    )
    (tmp_path / "backend" / "openapi.json").write_text(json.dumps(SPEC))
    with pytest.raises(DocgenError) as err:
        trace.generate(tmp_path)
    assert any("is not traced" in p for p in err.value.problems)


def test_render_rejects_unknown_placeholder() -> None:
    assert render("a @@x@@", {"x": "1"}) == "a 1"
    with pytest.raises(DocgenError):
        render("a @@y@@", {"x": "1"})


def test_diagrams_are_conservative() -> None:
    f = gherkin.parse("f.feature", FEATURE)
    chart = bddviz.feature_chart(1, f)
    assert chart.startswith("flowchart LR")
    assert "<" not in chart and '"x"' not in chart
    assert "When: I do it (+1 more)" in chart and "Given: a thing (+1 more)" in chart
    assert bddviz._clean("a" * 100).endswith("...")


def test_repo_docs_generate_and_are_fresh() -> None:
    files = main.build(ROOT)
    assert set(files) == set(GENERATED)
    assert main.stale(ROOT, files) == [], "run scripts/gen-docs.sh"
    assert main.build(ROOT) == files  # deterministic
    assert "erDiagram" in files["docs/db-design.md"]
    assert "ix_annotations_class_id" in files["docs/db-design.md"]
    assert "ON DELETE CASCADE" in files["docs/db-design.md"]
    assert "R12" in files["docs/monitoring-matrix.md"]


def test_check_mode_detects_stale_and_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main.main(["--check"]) == 0
    files = main.build(ROOT)
    assert main.stale(tmp_path, files)  # nothing on disk -> everything stale
    assert main.main(["--bogus"]) == 2
    assert main.main(["--help"]) == 0
    assert "usage" in capsys.readouterr().err


def test_main_fails_on_broken_requirements(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "backend").mkdir()
    (tmp_path / "docs" / "requirements.yml").write_text("requirements: []\n")
    (tmp_path / "backend" / "openapi.json").write_text(json.dumps(SPEC))
    assert main.main([], root=tmp_path) == 1
    assert "docgen: problems found" in capsys.readouterr().err


def test_monitoring_and_db_notes_cover_the_repo() -> None:
    assert "every 10s" in monitoring.generate(ROOT)["docs/monitoring-matrix.md"]
    assert "users" in dbdoc.generate(ROOT)["docs/db-design.md"]
