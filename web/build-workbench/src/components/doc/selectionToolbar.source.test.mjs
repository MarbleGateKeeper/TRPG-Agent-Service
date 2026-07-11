import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("selection toolbar uses DOM ranges, a body portal, and every dismissal path", async () => {
  const source = await readFile(new URL("./SelectionToolbar.tsx", import.meta.url), "utf8");

  assert.match(source, /createPortal/);
  assert.match(source, /useState<CSSProperties>\(\{ position: "fixed", visibility: "hidden" \}\)/);
  assert.match(source, /setStyle\(\{ position: "fixed", visibility: "hidden" \}\)/);
  assert.match(source, /range\.getBoundingClientRect\(\)/);
  assert.match(source, /domSelectionAnchor/);
  assert.match(source, /"selectionchange"/);
  assert.match(source, /"mouseup"/);
  assert.match(source, /"keyup"/);
  assert.match(source, /"touchend"/);
  assert.match(source, /event\.key === "Escape"/);
  assert.match(source, /"pointerdown"/);
  assert.match(source, /"scroll"/);
  assert.match(source, /document\.body/);
});
