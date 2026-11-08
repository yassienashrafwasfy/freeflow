export {};

// BDD scenarios (tests/) span many steps, each a separate vitest test, so the rendered UI and
// the mocks must survive between steps; the feature file cleans up after each scenario itself.
if ((expect.getState().testPath ?? "").includes("/tests/")) {
  process.env["RTL_SKIP_AUTO_CLEANUP"] = "true";
}
await import("@testing-library/jest-dom/vitest");
const { cleanup } = await import("@testing-library/react");

// Testing Library only auto-advances fake timers when it sees a `jest` global.
Object.assign(globalThis, {
  jest: { advanceTimersByTime: (ms: number) => vi.advanceTimersByTime(ms) },
});

if (process.env["RTL_SKIP_AUTO_CLEANUP"] !== "true") {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });
}
