# Mutation testing (Stryker)

```
cd frontend
npm run test:mutation        # ~5 min cold, minutes when reports/stryker-incremental.json exists
```

Config: `stryker.config.json` (vitest runner + TypeScript checker, `src/lib` and `src/components`,
concurrency 2, incremental, thresholds high 90 / low 80 / break 80). Reports go to `reports/`
(gitignored, like `.stryker-tmp/`). Run it under resource caps, e.g.
`systemd-run --user --scope -p MemoryMax=3G -p CPUQuota=400% nice -n 10 npm run test:mutation`
(`../scripts/profile.sh` sets `ulimit -v 8G`, which makes Node fail to allocate WebAssembly memory,
and its 300 s timeout is shorter than a cold run; the incremental file lets a killed run resume).

Result: 491 killed / 491 testable mutants = 100.00%. A further 318 mutants are rejected by the
TypeScript checker (they do not compile under the strict tsconfig) and are not counted.
First run was 95.93% (20 survivors); the survivors were killed with boundary tests for `hitTest`,
payload/URL assertions in `api`, undo-amend checks for resize, `lastBoxes` from loaded
boxes, stale-response and Escape tests, and digit-key tests.

## Accepted equivalent mutants

None remain at the time of writing. If a future run reports survivors that change no observable
behaviour, list them here (mutant, reason) as the backend's `tests/MUTATION.md` does. Candidates
seen during development and why they were not equivalent: `/^[1-9]/` and `/[1-9]$/` in
`keymap.ts` differ for keys such as `"12"` or `"01"` once more than nine classes exist, so they
are killed with `commandFor(ev("12"), 20)`.
