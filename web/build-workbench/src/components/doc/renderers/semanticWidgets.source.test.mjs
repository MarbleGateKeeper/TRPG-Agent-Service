import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("semantic table hides technical columns and localizes headers", async () => {
  const source = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");

  assert.match(source, /fieldLabel\(/);
  assert.match(source, /isTechnicalField\(/);
  assert.match(source, /function TableView\([\s\S]*hideTechnicalFields = true/);
  assert.match(source, /tableColumns\(filtered, hideTechnicalFields\)/);
  assert.match(source, /role="columnheader">\{fieldLabel\(column\)\}/);
  assert.match(source, /semanticCellText/);
});

test("semantic entities and timelines use manuscript titles and narrative-first fields", async () => {
  const source = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");

  assert.match(source, /function EntityView\([\s\S]*hideTechnicalFields = true/);
  assert.match(source, /function TimelineView\([\s\S]*hideTechnicalFields = true/);
  assert.match(source, /semanticItemTitle\(entity, index\)/);
  assert.match(source, /semanticItemTitle\(entry, index\)/);
  assert.match(source, /workbenchCopy\.doc\.itemFallback/);
  assert.match(source, /narrativeFieldKeys/);
  assert.match(source, /semanticFields\(/);
});

test("shared semantic record paths do not leak technical keys", async () => {
  const source = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");

  assert.match(source, /function GenericValue\([\s\S]*hideTechnicalFields = true/);
  assert.match(source, /function FieldGrid\([\s\S]*hideTechnicalFields = true/);
  assert.match(source, /fieldLabel\(key, nested\)/);
  assert.match(source, /hideTechnicalFields && isTechnicalField\(key\)/);
});
