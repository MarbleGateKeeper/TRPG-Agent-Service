import assert from "node:assert/strict";
import test from "node:test";

import { shownCandidateForNode } from "./reviewShownModel.ts";

const node = { id: "node-premise" };
const outline = [{ id: "node-premise", reviewUnitId: "review-premise" }];
const reviewUnits = [
  {
    id: "review-premise",
    currentContentHash: "hash-premise",
    effectiveStatus: "unshown",
  },
];

test("shownCandidateForNode ignores nodes without a review unit", () => {
  assert.equal(
    shownCandidateForNode(
      node,
      [{ id: "node-premise" }],
      reviewUnits,
      new Set(),
    ),
    null,
  );
});

test("shownCandidateForNode ignores pending and confirmed units", () => {
  for (const effectiveStatus of ["pending", "confirmed"]) {
    assert.equal(
      shownCandidateForNode(
        node,
        outline,
        [{ ...reviewUnits[0], effectiveStatus }],
        new Set(),
      ),
      null,
    );
  }
});

test("shownCandidateForNode ignores content hashes already sent", () => {
  assert.equal(
    shownCandidateForNode(
      node,
      outline,
      reviewUnits,
      new Set(["review-premise:hash-premise"]),
    ),
    null,
  );
});

test("shownCandidateForNode returns unshown and stale unit candidates", () => {
  for (const effectiveStatus of ["unshown", "stale"]) {
    assert.deepEqual(
      shownCandidateForNode(
        node,
        outline,
        [{ ...reviewUnits[0], effectiveStatus }],
        new Set(),
      ),
      { unitId: "review-premise", contentHash: "hash-premise" },
    );
  }
});
