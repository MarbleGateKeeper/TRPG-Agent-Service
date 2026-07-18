import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import { sealWorkbench } from "../../api/seal.ts";
import { workbenchCopy } from "../../copy.ts";

const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("seal API preserves the row-native materialization response", async () => {
  const originalFetch = globalThis.fetch;
  const rowNative = {
    status: "materialized",
    entityId: "scenario_1",
    versionId: "version_7",
    reason: null,
  };

  globalThis.fetch = async () => new Response(
    JSON.stringify({ ok: true, artifactIds: ["artifact_1"], rowNative }),
    { status: 200, headers: { "Content-Type": "application/json" } },
  );

  try {
    const result = await sealWorkbench("scenario");

    assert.deepEqual(result.rowNative, rowNative);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("seal API preserves a failed row-native materialization response", async () => {
  const originalFetch = globalThis.fetch;
  const rowNative = {
    status: "failed",
    entityId: null,
    versionId: null,
    reason: "materialization_error",
  };

  globalThis.fetch = async () => new Response(
    JSON.stringify({ ok: true, artifactIds: ["artifact_1"], rowNative }),
    { status: 200, headers: { "Content-Type": "application/json" } },
  );

  try {
    const result = await sealWorkbench("scenario");

    assert.deepEqual(result.rowNative, rowNative);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("seal result travels through the typed workbench flow into SealTab", async () => {
  const api = await readFile(new URL("../../api/seal.ts", import.meta.url), "utf8");
  const state = await readFile(new URL("../../state/useWorkbench.ts", import.meta.url), "utf8");
  const workspace = await readFile(new URL("./WorkspacePane.tsx", import.meta.url), "utf8");
  const sealTab = await readFile(new URL("./SealTab.tsx", import.meta.url), "utf8");

  assert.match(api, /export interface RowNativeMaterialization/);
  assert.match(api, /export interface SealWorkbenchResult/);
  assert.match(api, /rowNative\?: RowNativeMaterialization/);
  assert.match(api, /Promise<SealWorkbenchResult>/);

  assert.match(state, /type SealWorkbenchResult/);
  assert.match(state, /seal: \(productType: ProductType\) => Promise<SealWorkbenchResult>/);
  assert.match(state, /return executeSealFlow\(productType/);

  assert.match(workspace, /import type \{ SealWorkbenchResult \}/);
  assert.match(workspace, /onSeal: \(productType: ProductType\) => Promise<SealWorkbenchResult>/);
  assert.match(workspace, /onSeal=\{onSeal\}/);

  assert.match(sealTab, /type SealedProductResult/);
  assert.match(sealTab, /onSeal: \(productType: ProductType\) => Promise<SealWorkbenchResult>/);
  assert.match(sealTab, /useState<SealedProductResult \| null>/);
  assert.match(
    sealTab,
    /const \[preferredProductType, setPreferredProductType\] = useState<ProductType>/,
  );
  assert.match(
    sealTab,
    /const selectedProductType = retainedSealProduct\(\s*activeProductTypes,\s*preferredProductType,\s*fallbackProductType,\s*\)/,
  );
  assert.match(sealTab, /const sealedProductType = selectedProductType/);
  assert.match(sealTab, /const result = await onSeal\(sealedProductType\)/);
  assert.match(
    sealTab,
    /setSealResult\(\{\s*productType: sealedProductType,\s*rowNative: result\.rowNative \?\? null,\s*\}\)/,
  );
  assert.match(sealTab, /retainedSealProduct\(/);
  assert.match(sealTab, /sealResultPresentation\(sealResult, selectedProductType\)/);
});

test("SealTab renders materialized versions and failed recovery guidance", async () => {
  const sealTab = await readFile(new URL("./SealTab.tsx", import.meta.url), "utf8");

  assert.match(sealTab, /sealPresentation\?\.kind === "success"/);
  assert.match(sealTab, /workbenchCopy\.doc\.sealMaterialized\(sealPresentation\.versionId\)/);
  assert.match(sealTab, /releaseConfirmationPath\(/);
  assert.match(sealTab, /isReleaseProductType\(selectedProductType\)/);
  assert.match(sealTab, /sealPresentation\.entityId/);
  assert.match(sealTab, /workbenchCopy\.doc\.completeReleaseInformation/);
  assert.match(sealTab, /sealPresentation\?\.kind === "failure"/);
  assert.match(sealTab, /workbenchCopy\.doc\.sealMaterializationFailed/);
  assert.match(workbenchCopy.doc.sealMaterialized("version_7"), /version_7/);
  assert.match(workbenchCopy.doc.sealMaterializationFailed, /下载包自存/);
  assert.match(workbenchCopy.doc.sealMaterializationFailed, /重试/);
  assert.doesNotMatch(sealTab, HARDCODED_CJK);
});

test("SealTab preserves a product-bound result while switching products", async () => {
  const sealTab = await readFile(new URL("./SealTab.tsx", import.meta.url), "utf8");
  const selectProductBody = sealTab.match(
    /async function selectProductType[\s\S]*?\n  async function sealSelectedProduct/,
  )?.[0];

  assert.ok(selectProductBody, "selectProductType handler not found");
  assert.doesNotMatch(selectProductBody, /setSealResult/);
});

test("SealTab refreshes readiness for a retained product after preview changes", async () => {
  const sealTab = await readFile(new URL("./SealTab.tsx", import.meta.url), "utf8");
  const previewEffect = sealTab.match(
    /useEffect\(\(\) => \{[\s\S]*?\n  \}, \[preview[^\]]*\]\);/,
  )?.[0];

  assert.ok(previewEffect, "preview refresh effect not found");
  assert.match(previewEffect, /sealReadinessRefreshPlan\(preview\.readiness, selectedProductType\)/);
  assert.match(previewEffect, /readinessPlaceholder\(refresh\.productType\)/);
  assert.match(previewEffect, /loading: true/);
  assert.match(previewEffect, /readinessFor\(refresh\.productType, \{ fresh: true \}\)/);
  assert.match(previewEffect, /readinessRequestId\.current === requestId/);
  assert.match(previewEffect, /workbenchCopy\.doc\.operationFailed/);
  assert.match(sealTab, /readinessSnapshot\.preview === preview/);
  assert.match(sealTab, /currentSnapshot\?\.loading \?\? true/);
  assert.match(sealTab, /const disabled = readOnly \|\| busy \|\| loadingReadiness/);
});

test("SealTab gates overlapping seal requests and exposes local sealing state", async () => {
  const sealTab = await readFile(new URL("./SealTab.tsx", import.meta.url), "utf8");
  const sealHandler = sealTab.match(
    /async function sealSelectedProduct\(\) \{[\s\S]*?\n  \}/,
  )?.[0];

  assert.ok(sealHandler, "sealSelectedProduct handler not found");
  assert.match(sealTab, /createLatestRequestGate/);
  assert.match(sealTab, /const \[sealing, setSealing\] = useState\(false\)/);
  assert.match(sealHandler, /sealRequestGate\.current\.begin\(\)/);
  assert.match(sealHandler, /sealRequestGate\.current\.isCurrent\(requestId\)/);
  assert.match(sealHandler, /setSealing\(true\)/);
  assert.match(sealHandler, /setSealing\(false\)/);
  assert.match(sealTab, /const disabled = readOnly \|\| busy \|\| loadingReadiness \|\| sealing/);
  assert.match(sealTab, /disabled=\{busy \|\| loadingReadiness \|\| sealing\}/);
});
