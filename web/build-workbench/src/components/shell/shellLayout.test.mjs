import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";

test("shell layout keeps no JavaScript viewport breakpoint classifier", async () => {
  const source = await readFile(new URL("./shellLayout.ts", import.meta.url), "utf8");
  assert.doesNotMatch(source, /resolveShellLayout|switchMobilePane|width\s*[<>]=?\s*\d+/);
});
