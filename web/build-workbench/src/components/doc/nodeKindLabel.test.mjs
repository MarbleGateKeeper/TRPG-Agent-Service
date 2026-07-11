import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("node kind chips render localized labels with a generic fallback", async () => {
  const { nodeKindLabel } = await import("../../copy.ts");

  assert.equal(nodeKindLabel("section"), "章节");
  assert.equal(nodeKindLabel("beat"), "节拍");
  assert.equal(nodeKindLabel("custom"), "自定义段落");
  assert.equal(nodeKindLabel("source-file"), "源码文件");
  assert.equal(nodeKindLabel("some-future-kind"), "段落");
  assert.equal(nodeKindLabel(undefined), "段落");
});

test("document node header uses the localized node kind", async () => {
  const source = await readFile(new URL("./DocumentWorkbench.tsx", import.meta.url), "utf8");

  assert.match(source, /nodeKindLabel\(node\.nodeKind\)/);
  assert.doesNotMatch(source, />\{node\.nodeKind\}</);
});
