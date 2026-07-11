import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("virtual range bounds one thousand rows", async () => {
  const { visibleRange } = await import("./virtualListModel.ts");
  assert.deepEqual(
    visibleRange({
      itemCount: 1000,
      itemHeight: 44,
      viewportHeight: 440,
      scrollTop: 4400,
      overscan: 3,
    }),
    { start: 97, end: 113 },
  );
});

test("virtual range clamps empty and end-of-list viewports", async () => {
  const { visibleRange } = await import("./virtualListModel.ts");
  assert.deepEqual(
    visibleRange({
      itemCount: 0,
      itemHeight: 44,
      viewportHeight: 440,
      scrollTop: 0,
      overscan: 3,
    }),
    { start: 0, end: 0 },
  );
  assert.deepEqual(
    visibleRange({
      itemCount: 10,
      itemHeight: 44,
      viewportHeight: 220,
      scrollTop: 9999,
      overscan: 2,
    }),
    { start: 8, end: 10 },
  );
});

test("large document search pages use the virtual list", async () => {
  const source = await readFile(new URL("./DocumentOutline.tsx", import.meta.url), "utf8");
  assert.match(source, /import VirtualList from "\.\/VirtualList\.tsx"/);
  assert.match(source, /searchResults\.length > 20/);
  assert.match(source, /<VirtualList[\s\S]*items=\{searchResults\}/);

  const workbench = await readFile(new URL("./DocumentWorkbench.tsx", import.meta.url), "utf8");
  assert.match(
    workbench,
    /searchPage\?\.results\.some\(\(result\) => result\.nodeId === documentState\.activeNodeId\)/,
  );
});
