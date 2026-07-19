import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { workbenchCopy } from "../../copy.ts";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const routingSource = read("../../routing.ts");
const platformRoutesSource = read("../../routes/PlatformRoutes.tsx");
const appSource = read("../../App.tsx");
const homeSource = read("../HomePage.tsx");

test("content mode labels cover known modes and legacy fallbacks", () => {
  const label = workbenchCopy.platform.contentModeLabel;
  assert.equal(label?.("authored-scenario"), "常规创作");
  assert.equal(label?.("authored-sandbox"), "沙盒");
  assert.equal(label?.("freeform"), "自由形态");
  assert.equal(label?.("toolkit-generator"), "工具箱");
  assert.equal(label?.("hybrid"), "混合");
  assert.equal(label?.(undefined), "常规创作");
  assert.equal(label?.("future-mode"), "常规创作");
});

test("content mode labels add no page route or navigation item", () => {
  for (const source of [routingSource, platformRoutesSource, appSource, homeSource]) {
    assert.doesNotMatch(source, /contentMode|content-mode/);
  }
});
