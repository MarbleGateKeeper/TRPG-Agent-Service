import assert from "node:assert/strict";
import test from "node:test";

test("registry routes every approved renderer and unknown values to generic", async () => {
  const { rendererName } = await import("./rendererRegistryModel.ts");
  assert.equal(rendererName("reading"), "reading");
  assert.equal(rendererName("prose"), "reading");
  assert.equal(rendererName("field-grid"), "structure");
  assert.equal(rendererName("graph"), "structure");
  assert.equal(rendererName("table"), "structure");
  assert.equal(rendererName("catalog"), "structure");
  assert.equal(rendererName("entity"), "structure");
  assert.equal(rendererName("relation"), "structure");
  assert.equal(rendererName("timeline"), "structure");
  assert.equal(rendererName("markdown"), "structure");
  assert.equal(rendererName("schema"), "structure");
  assert.equal(rendererName("code"), "structure");
  assert.equal(rendererName("validation"), "structure");
  assert.equal(rendererName("future-renderer"), "generic");
});


test("registry dispatches by view mode so the toggle changes rendering", async () => {
  const { readFile } = await import("node:fs/promises");
  const source = await readFile(new URL("./RendererRegistry.tsx", import.meta.url), "utf8");

  assert.match(source, /viewMode === "reading"/);
  assert.match(source, /ReadingRenderer : StructureRenderer/);
  assert.match(source, /forceGeneric/);
});
