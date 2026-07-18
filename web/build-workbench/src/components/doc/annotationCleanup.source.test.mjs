import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("annotation copy has no dead keys or hardcoded TSX labels", async () => {
  const copy = await readFile(new URL("../../copy.ts", import.meta.url), "utf8");
  const anchorToolbar = await readFile(new URL("./AnchorToolbar.tsx", import.meta.url), "utf8");
  const editDialog = await readFile(new URL("./AnchoredEditDialog.tsx", import.meta.url), "utf8");
  const workbench = await readFile(new URL("./DocumentWorkbench.tsx", import.meta.url), "utf8");

  const deadKey = ["attention", "ZoneTitle"].join("");
  assert.equal(copy.includes(deadKey), false);
  assert.doesNotMatch(`${anchorToolbar}\n${editDialog}`, /提出想法|建议修改|精确改写/);
  assert.match(workbench, /<span className="sr-only">\{workbenchCopy\.doc\.search\}<\/span>/);
  assert.match(workbench, /placeholder=\{workbenchCopy\.doc\.search\}/);
});
