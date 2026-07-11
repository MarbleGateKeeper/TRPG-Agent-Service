import assert from "node:assert/strict";
import test from "node:test";

import { pendingCounts } from "./pendingCounts.ts";

test("pendingCounts prefers catalog decisions and counts readiness blockers", () => {
  assert.deepEqual(
    pendingCounts({
      catalog: { attentionCount: 7 },
      preview: {
        attentionCount: 3,
        readiness: { blockers: [{ reason: "first" }, { reason: "second" }] },
      },
    }),
    { decisions: 7, blockers: 2 },
  );
});

test("pendingCounts falls back to preview decisions", () => {
  assert.deepEqual(
    pendingCounts({
      catalog: null,
      preview: { attentionCount: 3, readiness: { blockers: [] } },
    }),
    { decisions: 3, blockers: 0 },
  );
});

test("pendingCounts returns zeroes without loaded resources", () => {
  assert.deepEqual(pendingCounts({ catalog: null, preview: null }), {
    decisions: 0,
    blockers: 0,
  });
});
