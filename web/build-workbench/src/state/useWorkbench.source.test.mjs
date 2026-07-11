import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("workbench resources refresh independently without a broad loadAll path", async () => {
  const source = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");

  assert.doesNotMatch(source, /\bloadAll\b/);
  for (const loader of [
    "loadShell",
    "loadConversation",
    "loadCatalog",
    "loadAttention",
    "loadReviewUnits",
    "loadNode",
  ]) {
    assert.match(source, new RegExp(`\\b${loader}\\b`));
  }
  assert.match(source, /invalidationForReviewDecision/);
  assert.match(source, /nodes-invalidated/);
});
