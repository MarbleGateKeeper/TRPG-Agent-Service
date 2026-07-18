import assert from "node:assert/strict";
import test from "node:test";
import * as sealModel from "./sealModel.ts";
import {
  artifactDownloadHref,
  artifactLabel,
  canApplyPatch,
  canRejectPatch,
  dependencyLines,
  patchComparison,
  pendingReviewUnits,
  readinessSummary,
  sealProductChoices,
} from "./sealModel.ts";

const pendingReview = {
  id: "rev_locations",
  productType: "scenario",
  title: "地点",
  purpose: "section",
  blockingLevel: "required",
  anchor: {
    productType: "scenario",
    sourceKind: "draft-content",
    sourceKey: "scenario:active-draft",
    jsonPointer: "/locations",
    revision: { contentHash: "a".repeat(64) },
  },
  currentContentHash: "a".repeat(64),
  effectiveStatus: "pending",
  history: [],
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
    counts: { confirmedReviewUnits: 2, requiredReviewUnits: 5 },
    materials: {},
  });

  assert.deepEqual(summary, {
    confirmed: 2,
    required: 5,
    blockers: 2,
    warnings: 1,
  });
});

test("pendingReviewUnits lists only unconfirmed advisory units", () => {
  const advisoryPending = { ...pendingReview, id: "rev_advisory", blockingLevel: "advisory" };
  const advisoryConfirmed = {
    ...pendingReview,
    id: "rev_advisory_confirmed",
    blockingLevel: "advisory",
    effectiveStatus: "confirmed",
  };
  const requiredPending = { ...pendingReview, id: "rev_required", blockingLevel: "required" };
  const requiredStale = {
    ...pendingReview,
    id: "rev_required_stale",
    blockingLevel: "required",
    effectiveStatus: "stale",
  };

  assert.deepEqual(
    pendingReviewUnits([advisoryPending, advisoryConfirmed, requiredPending, requiredStale]).map(
      (review) => review.id,
    ),
    ["rev_advisory"],
  );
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

test("seal result presentation requires a valid result for the selected product", () => {
  const present = sealModel.sealResultPresentation;
  assert.equal(typeof present, "function");

  const materialized = {
    productType: "rule-package",
    rowNative: {
      status: "materialized",
      entityId: "rule_1",
      versionId: "version_rule_7",
      reason: null,
    },
  };
  const failed = {
    productType: "rule-package",
    rowNative: {
      status: "failed",
      entityId: null,
      versionId: null,
      reason: "materialization_error",
    },
  };

  assert.deepEqual(present(materialized, "rule-package"), {
    kind: "success",
    entityId: "rule_1",
    versionId: "version_rule_7",
  });
  assert.deepEqual(present(failed, "rule-package"), { kind: "failure" });
  assert.equal(present(null, "rule-package"), null);
  assert.equal(present({ productType: "rule-package", rowNative: null }, "rule-package"), null);
  assert.equal(present({
    productType: "rule-package",
    rowNative: { status: "skipped", entityId: null, versionId: null, reason: "not_supported" },
  }, "rule-package"), null);
  assert.equal(present({
    productType: "rule-package",
    rowNative: { status: "future-status", entityId: null, versionId: null, reason: null },
  }, "rule-package"), null);
  assert.equal(present({
    productType: "rule-package",
    rowNative: { status: "materialized", entityId: "rule_1", versionId: null, reason: null },
  }, "rule-package"), null);
  assert.equal(present(materialized, "scenario"), null);
  assert.deepEqual(present(materialized, "rule-package"), {
    kind: "success",
    entityId: "rule_1",
    versionId: "version_rule_7",
  });
});

test("preview refresh retains an available selected seal product", () => {
  const retain = sealModel.retainedSealProduct;
  assert.equal(typeof retain, "function");

  assert.equal(
    retain(["scenario", "rule-package"], "rule-package", "scenario"),
    "rule-package",
  );
  assert.equal(
    retain(["scenario"], "rule-package", "scenario"),
    "scenario",
  );
  assert.equal(
    retain(["background-package"], "rule-package", "scenario"),
    "background-package",
  );
  assert.equal(retain([], "rule-package", "scenario"), "scenario");
});

test("readiness refresh uses matching preview data or fetches the retained product", () => {
  const planRefresh = sealModel.sealReadinessRefreshPlan;
  assert.equal(typeof planRefresh, "function");

  const previewReadiness = {
    ready: false,
    productType: "scenario",
    blockers: [{ reason: "new_blocker" }],
    counts: {},
    materials: {},
  };
  const matching = planRefresh(previewReadiness, "scenario");
  assert.equal(matching.kind, "preview");
  assert.equal(matching.readiness, previewReadiness);
  assert.deepEqual(planRefresh(previewReadiness, "rule-package"), {
    kind: "fetch",
    productType: "rule-package",
  });
});

test("latest seal request wins when overlapping promises resolve out of order", async () => {
  const createGate = sealModel.createLatestRequestGate;
  assert.equal(typeof createGate, "function");

  const gate = createGate();
  const oldRequest = deferred();
  const newRequest = deferred();
  const updates = [];
  let sealing = false;

  async function run(request, label) {
    const requestId = gate.begin();
    sealing = true;
    try {
      const value = await request.promise;
      if (gate.isCurrent(requestId)) {
        updates.push(`${label}:${value}`);
      }
    } finally {
      if (gate.isCurrent(requestId)) {
        sealing = false;
      }
    }
  }

  const oldRun = run(oldRequest, "old");
  const newRun = run(newRequest, "new");
  newRequest.resolve("new-result");
  await newRun;
  oldRequest.resolve("old-result");
  await oldRun;

  assert.deepEqual(updates, ["new:new-result"]);
  assert.equal(sealing, false);
});

function deferred() {
  let resolve;
  const promise = new Promise((next) => {
    resolve = next;
  });
  return { promise, resolve };
}
