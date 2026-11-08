# freeflow frontend

React 19 + TypeScript + Vite. Node 22 (`.nvmrc`). Every check below is an npm script and
mirrors a backend check (ruff, black, mypy strict, pytest-cov 98%, mutmut, OpenAPI contract).

| Script                                    | What it does                                                                                                               | Backend twin            |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | ----------------------- |
| `npm run lint`                            | ESLint (typescript-eslint strict + stylistic type-checked, react, react-hooks, jsx-a11y, import order), `--max-warnings 0` | ruff                    |
| `npm run format:check` / `npm run format` | Prettier check / write                                                                                                     | black                   |
| `npm run typecheck`                       | `tsc --noEmit` (strict, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes`, ...)                                     | mypy --strict           |
| `npm run gen:api`                         | Regenerate `src/lib/api-types.ts` from `../backend/openapi.json`                                                           | OpenAPI snapshot        |
| `npm run check:api`                       | Fails when `api-types.ts` is stale                                                                                         | openapi contract hook   |
| `npm test`                                | vitest (unit, component, Gherkin in `tests/features`) with a 98% coverage gate over `src/lib` + `src/components`           | pytest-cov + pytest-bdd |
| `npm run test:mutation`                   | Stryker over `src/lib` + `src/components`, break at 80% (see `MUTATION.md`)                                                | mutmut                  |
| `npm run audit`                           | `npm audit --audit-level=high`                                                                                             | dependency scan         |
| `npm run check`                           | lint, format:check, typecheck, check:api, test, audit                                                                      | CI aggregate            |

`npm run build` only type-checks and bundles (no lint, no tests). Install with `npm ci`; the
lockfile pins everything. The `../.pre-commit-config.yaml` frontend hooks call these scripts.

API types: never hand-write request/response shapes. Change the backend, refresh
`backend/openapi.json`, then run `npm run gen:api` and commit the result.
