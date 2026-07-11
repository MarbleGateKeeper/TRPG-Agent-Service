import assert from "node:assert/strict";
import test from "node:test";

import {
  initialDocumentState,
  invalidationForReviewDecision,
  nodeCacheKey,
  reduceDocumentState,
  reviewDotStatus,
  visibleOutlineNodes,
} from "./documentState.ts";

const catalog = {
  products: [
    {
      productType: "scenario",
      title: "Glass City",
      readOnly: false,
      supportedViews: ["reading", "structure"],
      outline: [
        {
          id: "node-1",
          title: "Premise",
          nodeKind: "section",
          renderer: "reading",
          childCount: 0,
          hasBody: true,
          attentionCount: 0,
        },
      ],
    },
  ],
  attentionCount: 0,
  reviewCounts: {},
};

const node = {
  id: "node-1",
  title: "Premise",
  nodeKind: "section",
  renderer: "reading",
  payload: { premise: "The gate opens." },
  anchor: {
    productType: "scenario",
    sourceKind: "draft-content",
    sourceKey: "scenario:active-draft",
    jsonPointer: "/premise",
    revision: { contentHash: "a".repeat(64) },
  },
  referenceIds: [],
  capabilities: { discuss: true, requestChange: true, directPatch: true },
  etag: "a".repeat(64),
};

test("catalog selection chooses the first readable node and preserves view mode", () => {
  const reading = reduceDocumentState(initialDocumentState(), {
    type: "view-mode-selected",
    viewMode: "structure",
  });
  const loaded = reduceDocumentState(reading, { type: "catalog-loaded", catalog });

  assert.equal(loaded.activeProductType, "scenario");
  assert.equal(loaded.activeNodeId, "node-1");
  assert.equal(loaded.viewMode, "structure");
});

test("document state preserves loaded nodes when one request fails", () => {
  const first = reduceDocumentState(initialDocumentState(), { type: "catalog-loaded", catalog });
  const loaded = reduceDocumentState(first, {
    type: "node-loaded",
    productType: "scenario",
    node,
  });
  const failed = reduceDocumentState(loaded, {
    type: "node-failed",
    productType: "scenario",
    nodeId: "other",
    error: "offline",
  });

  assert.deepEqual(failed.nodes["scenario:node-1"], node);
  assert.equal(failed.nodeErrors["scenario:other"], "offline");
});

test("node invalidation removes only server-named resources", () => {
  const first = reduceDocumentState(initialDocumentState(), { type: "catalog-loaded", catalog });
  const loaded = reduceDocumentState(first, {
    type: "node-loaded",
    productType: "scenario",
    node,
  });
  const withOther = {
    ...loaded,
    nodes: {
      ...loaded.nodes,
      "scenario:node-2": { ...node, id: "node-2" },
    },
  };
  const invalidated = reduceDocumentState(withOther, {
    type: "nodes-invalidated",
    nodeIds: ["node-1"],
  });

  assert.equal(invalidated.nodes[nodeCacheKey("scenario", "node-1")], undefined);
  assert.equal(invalidated.nodes[nodeCacheKey("scenario", "node-2")].id, "node-2");
});

test("review decision invalidates only counts and server-named related nodes", () => {
  assert.deepEqual(invalidationForReviewDecision({ invalidatedNodeIds: ["node-1"] }), {
    reloadCatalog: true,
    reloadReviewUnits: true,
    nodeIds: ["node-1"],
  });
});

test("visibleOutlineNodes keeps every node in reading and structure modes", () => {
  const outline = [
    { id: "reading", renderer: "reading" },
    { id: "schema", renderer: "schema" },
    { id: "graph", renderer: "graph" },
  ];

  assert.deepEqual(visibleOutlineNodes(outline, "reading"), outline);
  assert.deepEqual(visibleOutlineNodes(outline, "structure"), outline);
});

test("reviewDotStatus returns the bound unit status or null", () => {
  const reviewUnits = [
    {
      id: "review-1",
      effectiveStatus: "stale",
    },
  ];

  assert.equal(
    reviewDotStatus({ id: "node-1", reviewUnitId: "review-1" }, reviewUnits),
    "stale",
  );
  assert.equal(reviewDotStatus({ id: "node-2" }, reviewUnits), null);
});
