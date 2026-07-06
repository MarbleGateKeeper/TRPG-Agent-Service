import assert from "node:assert/strict";
import test from "node:test";
import { resolveShellLayout, switchMobilePane } from "./shellLayout.ts";

test("resolveShellLayout classifies desktop, compact, and mobile widths", () => {
  assert.deepEqual(resolveShellLayout(1440), { mode: "desktop", showBottomTabs: false });
  assert.deepEqual(resolveShellLayout(1000), { mode: "compact", showBottomTabs: false });
  assert.deepEqual(resolveShellLayout(375), { mode: "mobile", showBottomTabs: true });
});

test("switchMobilePane only accepts chat and workspace panes", () => {
  assert.equal(switchMobilePane("chat"), "chat");
  assert.equal(switchMobilePane("workspace"), "workspace");
  assert.equal(switchMobilePane("downloads"), "chat");
});
