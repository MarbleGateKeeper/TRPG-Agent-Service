import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";

test("annotation toolbars use compact copy-driven controls and hide in read-only", async () => {
  const toolbar = await readFile(new URL("./AnchorToolbar.tsx", import.meta.url), "utf8");
  const reading = await readFile(new URL("./renderers/ReadingRenderer.tsx", import.meta.url), "utf8");
  const structure = await readFile(new URL("./renderers/StructureRenderer.tsx", import.meta.url), "utf8");
  const styles = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));

  assert.match(toolbar, /variant\?: "full" \| "compact"/);
  assert.match(toolbar, /workbenchCopy\.anchor\./);
  assert.match(toolbar, /if \(!anchor \|\| readOnly\) return null/);
  assert.equal((toolbar.match(/aria-label=\{compact \? workbenchCopy\.anchor\./g) ?? []).length, 3);
  assert.doesNotMatch(toolbar, /提出想法|建议修改|精确改写/);
  assert.doesNotMatch(toolbar, /disabled=\{!requestChange\}/);
  assert.equal((reading.match(/variant="compact"/g) ?? []).length, 2);
  assert.match(structure, /readOnly=\{readOnly\}/);
  assert.match(styles, /\.reading-field:hover/);
  assert.match(styles, /:focus-within/);
  assert.match(styles, /@media \(pointer: coarse\)/);
  assert.match(styles, /\.sr-only/);
});
