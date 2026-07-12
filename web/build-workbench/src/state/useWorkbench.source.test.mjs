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

test("review shown refreshes shell readiness after the local unit update", async () => {
  const source = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");
  const markShownBody = source.match(
    /const markReviewShown = useCallback\((?<body>[\s\S]*?)\n\s*const uploadMaterial/,
  )?.groups?.body;

  assert.ok(markShownBody, "markReviewShown callback not found");
  assert.match(markShownBody, /dispatchDocument\(\{ type: "review-updated"/);
  assert.match(markShownBody, /await loadShell\(\)/);
});

test("terminal refresh clears the locally-answered attention set", async () => {
  const { readFile } = await import("node:fs/promises");
  const source = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");
  const terminal = source.slice(source.indexOf("const handleTerminal"));

  assert.match(terminal, /answeredAttentionRef\.current = new Set\(\)/);
  assert.match(terminal, /setAnsweredVersion/);
});
