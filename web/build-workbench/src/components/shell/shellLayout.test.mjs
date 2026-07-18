import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import { switchMobilePane } from "./shellLayout.ts";

test("shell layout keeps no JavaScript viewport breakpoint classifier", async () => {
  const source = await readFile(new URL("./shellLayout.ts", import.meta.url), "utf8");
  assert.doesNotMatch(source, /resolveShellLayout|width\s*[<>]=?\s*\d+/);
});

test("switchMobilePane only accepts chat and workspace panes", () => {
  assert.equal(switchMobilePane("chat"), "chat");
  assert.equal(switchMobilePane("workspace"), "workspace");
  assert.equal(switchMobilePane("downloads"), "chat");
});
