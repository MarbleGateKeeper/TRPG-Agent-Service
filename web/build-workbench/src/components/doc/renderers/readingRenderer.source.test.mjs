import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("reading renderer keeps playable fields visible beside author text", async () => {
  const source = await readFile(new URL("./ReadingRenderer.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(source, /structuralCollapsed/);
  assert.doesNotMatch(source, /<details\b/);
  assert.match(source, /authorText/);
  assert.match(source, /Object\.entries/);
});

test("reading renderer uses manuscript labels and hides technical fields", async () => {
  const source = await readFile(new URL("./ReadingRenderer.tsx", import.meta.url), "utf8");
  const copy = await readFile(new URL("../../../copy.ts", import.meta.url), "utf8");

  assert.doesNotMatch(source, /function humanizeKey/);
  assert.match(source, /fieldLabel\(/);
  assert.match(source, /isTechnicalField\(/);
  assert.match(source, /\.filter\(\(\[key\]\) => !isTechnicalField\(key\)\)/);
  assert.match(source, /workbenchCopy\.doc\.itemFallback/);
  assert.match(source, /reading-sequence-title/);
  assert.match(copy, /itemFallback:\s*\(index: number\) => `条目 \$\{index\}`/);
});

test("sealed renderer toolbars render no annotation controls", async () => {
  const reading = await readFile(new URL("./ReadingRenderer.tsx", import.meta.url), "utf8");
  const structure = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");
  const toolbar = await readFile(new URL("../AnchorToolbar.tsx", import.meta.url), "utf8");

  assert.match(reading, /readOnly=\{readOnly\}/);
  assert.match(structure, /readOnly=\{readOnly\}/);
  assert.match(toolbar, /if \(!anchor \|\| readOnly\) return null/);
  assert.doesNotMatch(toolbar, /disabled=\{!requestChange\}/);
});

test("reading renderer delegates text selections to the floating toolbar", async () => {
  const source = await readFile(new URL("./ReadingRenderer.tsx", import.meta.url), "utf8");

  assert.match(source, /SelectionToolbar/);
  assert.match(source, /ref=\{containerRef\}/);
  assert.doesNotMatch(source, /onMouseUp=\{captureSelection\}/);
  assert.doesNotMatch(source, /selectionAnchor/);
});

test("top-level identity title is not repeated under the node heading", async () => {
  const { readFile } = await import("node:fs/promises");
  const source = await readFile(new URL("./ReadingRenderer.tsx", import.meta.url), "utf8");

  assert.match(source, /topHiddenIdentityKey\(payload, node\.title\)/);
  assert.match(source, /key !== hiddenIdentityKey/);
});
