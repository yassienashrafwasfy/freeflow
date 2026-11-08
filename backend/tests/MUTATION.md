# Mutation testing

```
cd backend
uv run mutmut run --max-children 1 > /tmp/mm.log 2>&1   # ~8 min
uv run mutmut results
uv run mutmut show <name>
```

mutmut runs pytest with `--no-cov -p no:xdist --ignore=tests/bdd` (see
`[tool.mutmut]` in `pyproject.toml`): one process, the shared default database
(`db_url` returns it when `PYTEST_XDIST_WORKER` is unset), and only the fast API
and unit tests. Do not run other tests against Postgres while it runs.

Result: see the final number at the bottom of this file. Survivors below are
equivalent mutants (no observable behavior change) and are accepted.

| Mutant | Why it is equivalent |
| --- | --- |
| `security.make_token` drops `algorithm="HS256"` | PyJWT's default algorithm is HS256. |
| `api.probe_image` `(im.format or "XXXX")` | Pillow always sets `format` for images opened from bytes; the fallback is unreachable. |
| `api.current_user` header name `"AUTHORIZATION"` | HTTP header lookup is case-insensitive. |
| `api.current_user` default `"XXXX"` for missing header / non-Bearer token | `"XXXX"` is not a valid JWT, so it is rejected exactly like `""`. |
| `api.current_user` `uid is not None or True` | `session.get(User, None)` returns `None`, same 401. |
| `api.owned_image` `.join(Project, None)` / `.join(Project, )` | SQLAlchemy infers the join condition from the single FK between the tables. |

Last run: 429 / 437 killed (98.2%); the 8 survivors are exactly the equivalent
mutants listed above (previously 420 / 437, 96.1%).
