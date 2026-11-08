// Fails when src/lib/api-types.ts is stale relative to ../backend/openapi.json.
import { execFileSync } from "node:child_process";
import { readFileSync, rmSync } from "node:fs";

const tmp = ".api-types.check.ts";
try {
  execFileSync("npx", ["openapi-typescript", "../backend/openapi.json", "-o", tmp], {
    stdio: "ignore",
  });
  if (readFileSync(tmp, "utf8") !== readFileSync("src/lib/api-types.ts", "utf8")) {
    console.error("src/lib/api-types.ts is stale: run `npm run gen:api` and commit it.");
    process.exit(1);
  }
  console.log("api-types.ts is up to date");
} finally {
  rmSync(tmp, { force: true });
}
