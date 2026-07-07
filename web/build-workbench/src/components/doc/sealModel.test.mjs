import assert from "node:assert/strict";
import test from "node:test";
import {
  artifactDownloadHref,
  artifactLabel,
  canApplyPatch,
  canRejectPatch,
  dependencyLines,
  patchComparison,
  readinessSummary,
  sealProductChoices,
  unboundReviewBlocks,
} from "./sealModel.ts";

const linkedBlock = {
  id: "block_locations",
  productType: "scenario",
  section: "locations",
  title: "地点",
  content: "玻璃穹顶",
  draftRef: { draftId: "draft_1", draftType: "scenario", version: 2 },
  sourceEventIds: [],
};

const linkedReview = {
  id: "rev_locations",
  productType: "scenario",
  blockType: "locations",
  required: true,
  status: "shown",
  draftId: "draft_1",
  draftVersion: 2,
  draftPath: ["locations"],
  contentHash: "hash_1",
  title: "地点",
  shownEventIds: [],
  decisionEventIds: [],
  decisions: [],
};

test("readinessSummary separates confirmed counts, blockers, and warnings", () => {
  const summary = readinessSummary({
    ready: false,
    productType: "scenario",
    blockers: [
      { reason: "unconfirmed_required_review_block", severity: "blocker" },
      { reason: "playability_warning", severity: "warning" },
      { reason: "missing_semantic_gate_report" },
    ],
    counts: { confirmedReviewBlocks: 2, requiredReviewBlocks: 5 },
    materials: {},
  });

  assert.deepEqual(summary, {
    confirmed: 2,
    required: 5,
    blockers: 2,
    warnings: 1,
  });
});

test("unboundReviewBlocks excludes review blocks that belong to visible sections", () => {
  const looseReview = {
    ...linkedReview,
    id: "rev_loose",
    draftPath: ["beats"],
    blockType: "beats",
  };

  assert.deepEqual(unboundReviewBlocks([linkedReview, looseReview], [linkedBlock]).map((review) => review.id), [
    "rev_loose",
  ]);
});

test("patch action helpers only enable valid terminal actions", () => {
  const readyPatch = { id: "patch_ready", status: "ready", structuredPatch: [{ op: "replace", path: "/a", value: 1 }] };
  const mappedPatch = { id: "patch_mapped", status: "mapped", structuredPatch: [{ op: "replace", path: "/a", value: 1 }] };
  const appliedPatch = { id: "patch_applied", status: "applied", structuredPatch: [] };

  assert.equal(canApplyPatch(readyPatch), true);
  assert.equal(canApplyPatch(mappedPatch), false);
  assert.equal(canRejectPatch(readyPatch), true);
  assert.equal(canRejectPatch(appliedPatch), false);
});

test("artifact helpers produce readable labels and stable download hrefs", () => {
  const artifact = {
    artifactId: "art_1234567890",
    manifestSummary: { bundleType: "scenario" },
    sizeBytes: 2049,
    retentionExpiresAt: "2026-07-20T00:00:00Z",
  };

  assert.equal(artifactLabel(artifact), "剧本封包");
  assert.equal(artifactDownloadHref(artifact), "/build-workbench/api/artifacts/art_1234567890/download");
});

test("sealProductChoices returns Chinese product choices only when multiple products are active", () => {
  assert.deepEqual(sealProductChoices(["scenario"]), []);
  assert.deepEqual(sealProductChoices(["scenario", "background-package", "rule-package"]), [
    { value: "scenario", label: "剧本" },
    { value: "background-package", label: "背景资料包" },
    { value: "rule-package", label: "规则包" },
  ]);
});

test("dependencyLines formats resolved package pins for the seal card", () => {
  assert.deepEqual(
    dependencyLines([
      { package: "雪国边境设定集", version: "1.2" },
      { package: "pkg.lantern-rules", version: "0.4.0" },
    ]),
    ["雪国边境设定集 v1.2", "pkg.lantern-rules v0.4.0"],
  );
});

test("patchComparison returns original and edited markdown when present", () => {
  assert.deepEqual(
    patchComparison({
      originalMarkdown: "旧版段落",
      authorEditedMarkdown: "新版段落",
    }),
    {
      original: "旧版段落",
      edited: "新版段落",
    },
  );
  assert.deepEqual(
    patchComparison({
      originalMarkdown: "   ",
      authorEditedMarkdown: null,
    }),
    {},
  );
});
