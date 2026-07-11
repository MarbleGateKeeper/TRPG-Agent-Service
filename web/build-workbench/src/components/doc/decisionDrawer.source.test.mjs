import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("decision drawer is a focus-managed dialog with conflict-preserving forms", async () => {
  const source = await readFile(new URL("./DecisionDrawer.tsx", import.meta.url), "utf8");
  assert.match(source, /role="dialog"/);
  assert.match(source, /aria-modal="true"/);
  assert.match(source, /Escape/);
  assert.match(source, /openerRef\.current\?\.focus/);
  assert.match(source, /attention_changed/);
  assert.match(source, /crypto\.randomUUID/);
  assert.match(source, /item\.type !== "review"/);
  assert.doesNotMatch(source, /edited/);
});
