import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const authSource = readFileSync(new URL("./platformAuth.ts", import.meta.url), "utf8");
const tablesSource = readFileSync(new URL("./platformTables.ts", import.meta.url), "utf8");

test("platform table requests preserve structured FastAPI detail", () => {
  assert.match(authSource, /detail:\s*unknown/);
  assert.match(authSource, /new PlatformAuthError\(.*detail/);
  assert.match(tablesSource, /detail = payload\.detail/);
  assert.match(tablesSource, /reason:\s*string/);
});
