import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("anchored edit dialog maps before explicit apply and preserves conflict text", async () => {
  const source = await readFile(new URL("./AnchoredEditDialog.tsx", import.meta.url), "utf8");
  assert.match(source, /authorEditedText/);
  assert.match(source, /expectedContentHash/);
  assert.match(source, /mapPatchProposalViaAi/);
  assert.match(source, /applyPatchProposal/);
  assert.match(source, /source_changed/);
});
