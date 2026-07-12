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
  assert.match(source, /<div className="structure-table-row" key=\{itemIdentity\(row, index\)\} role="row">/);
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

test("graph edges resolve internal node references to manuscript labels", async () => {
  const source = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");
  const { fieldLabel } = await import("../../../copy.ts");

  assert.match(source, /graphEdgeForReading\(/);
  assert.match(source, /nodeLabels/);
  assert.equal(fieldLabel("from"), "起点");
  assert.equal(fieldLabel("to"), "终点");
});

test("schema roots and leaf metadata use manuscript labels", async () => {
  const source = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");
  const { fieldLabel } = await import("../../../copy.ts");

  assert.match(source, /const displayName = name === "root" \? fieldLabel\("root"\) : name/);
  assert.match(source, /<strong>\{displayName\}<\/strong>/);
  assert.equal(fieldLabel("type"), "类型");
});

test("generic record paths hide the identity key promoted into the label", async () => {
  const { readFile } = await import("node:fs/promises");
  const source = await readFile(new URL("./StructureRenderer.tsx", import.meta.url), "utf8");

  assert.match(source, /hiddenIdentityKey\?: string/);
  assert.match(source, /key !== hiddenIdentityKey/);
});
