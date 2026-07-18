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

test("preview mutations share generation-aware readiness invalidation", async () => {
  const source = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");

  assert.match(source, /new ReadinessCache\(fetchWorkbenchReadiness\)/);
  assert.match(source, /const applyPreview = useCallback/);
  assert.match(source, /readinessCache\.current\.replacePreview\(nextPreview\.readiness\)/);
  assert.match(source, /applyPreviewReadiness\(result\.readiness\)/);
  assert.match(source, /readinessCache\.current\.read\(productType, options\)/);
});

test("seal uses its dedicated result-preserving refresh flow", async () => {
  const source = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");
  const sealBody = source.match(
    /const seal = useCallback\((?<body>[\s\S]*?)\n\s*useEffect/,
  )?.groups?.body;

  assert.ok(sealBody, "seal callback not found");
  assert.match(source, /executeSealFlow/);
  assert.match(sealBody, /postSeal: sealWorkbench/);
  assert.match(sealBody, /applyPreview/);
  assert.match(sealBody, /refreshPreview: loadShell/);
  assert.doesNotMatch(sealBody, /runAndRefresh/);
});

test("material removal applies an optimistic filter through its dedicated flow", async () => {
  const source = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");
  const removeBody = source.match(
    /const removeMaterial = useCallback\((?<body>[\s\S]*?)\n\s*const refreshPatchResources/,
  )?.groups?.body;

  assert.ok(removeBody, "removeMaterial callback not found");
  assert.match(source, /executeMaterialRemovalFlow/);
  assert.match(removeBody, /deleteMaterial: removeWorkbenchMaterial/);
  assert.match(removeBody, /setPreview/);
  assert.match(removeBody, /materials\.filter\(\(material\) => material\.id !== removedMaterialId\)/);
  assert.match(removeBody, /refreshPreview: loadShell/);
  assert.match(removeBody, /recordError/);
  assert.doesNotMatch(removeBody, /runAndRefresh/);
});
