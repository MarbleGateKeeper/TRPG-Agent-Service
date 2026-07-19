import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("./Composer.tsx", import.meta.url), "utf8");

test("composer routes dropped files through the existing upload handler", () => {
  assert.match(source, /onDragOver=\{\(event\) => \{/);
  assert.match(source, /event\.dataTransfer\.files/);
  assert.match(source, /onDrop=\{\(event\) => \{/);
  assert.match(source, /void handleUpload\(event\.dataTransfer\.files\)/);
});

test("composer routes pasted files through the existing upload handler", () => {
  assert.match(source, /onPaste=\{\(event\) => \{/);
  assert.match(source, /event\.clipboardData\.files/);
  assert.match(source, /const files = event\.clipboardData\.files/);
  assert.match(source, /void handleUpload\(files\)/);
  assert.match(source, /event\.preventDefault\(\)/);
});

test("composer keeps the upload entry in the conversation surface", () => {
  assert.match(source, /title=\{workbenchCopy\.chat\.upload\}/);
  assert.match(source, /onClick=\{\(\) => fileInputRef\.current\?\.click\(\)\}/);
});

test("composer labels file references when the upload has no title", () => {
  assert.match(source, /title: material\.title \|\| material\.fileName \|\| material\.id/);
});
