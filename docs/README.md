# FreeFlow documentation

Generated files are rebuilt by `scripts/gen-docs.sh` (and verified by `scripts/gen-docs.sh --check`,
which `scripts/check-all.sh` and the pre-commit hook run). Do not edit them by hand.

| Document | Kind | Source of truth |
|---|---|---|
| [architecture.md](architecture.md) | hand-written | - |
| [db-design.md](db-design.md) | generated | SQLAlchemy models in `backend/src/freeflow/db.py` |
| [traceability-matrix.md](traceability-matrix.md) / [.csv](traceability-matrix.csv) | generated | [requirements.yml](requirements.yml), `# REQ:` comments in `.feature` files, `backend/openapi.json`, test files |
| [monitoring-matrix.md](monitoring-matrix.md) | generated | `tools/docgen/templates/monitoring-matrix.md`, `docker-compose.yml`, `config.py` |
| [bdd-diagram.md](bdd-diagram.md) | generated | all `.feature` files, `tools/docgen/templates/*.mmd` |

Other references: `backend/openapi.json` (API contract), `backend/perf/` (query and load profiles),
`frontend/MUTATION.md` and `backend/tests/MUTATION.md` (mutation testing), `scripts/README.md`
(automation scripts).

## Adding a requirement or scenario

1. Add the requirement to `requirements.yml` (stable id, story, operations, tests, code).
2. Put `# REQ: REQ-XXX-NNN` on the line above each `Scenario` in the `.feature` files
   (a `# REQ:` above `Feature:` applies to every scenario in the file).
3. Run `scripts/gen-docs.sh`. It fails if a requirement has no scenario or test, or if a scenario
   or an API operation is not traced to a requirement.
