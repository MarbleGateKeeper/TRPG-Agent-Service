import assert from "node:assert/strict";
import test from "node:test";
import { composePayload } from "./composerModel.ts";

const anchor = {
  productType: "scenario",
  sourceKind: "draft-content",
  sourceKey: "scenario:active-draft",
  semanticId: "arrival",
  revision: { contentHash: "a".repeat(64), draftVersion: 1 },
};

function anchorContext(value, intent = "discussion") {
  return { kind: "source-anchor", title: "抵达", anchor: value, intent };
}

test("composer sends at most eight deduplicated source anchors", () => {
  const contexts = [
    anchorContext(anchor),
    anchorContext({ ...anchor, revision: { contentHash: "b".repeat(64), draftVersion: 2 } }),
    ...Array.from({ length: 9 }, (_, index) => anchorContext({ ...anchor, semanticId: `node-${index}` })),
  ];
  const result = composePayload("比较它", contexts);
  assert.equal(result.messageText, "比较它");
  assert.equal(result.context.sourceAnchors.length, 8);
  assert.equal(result.context.sourceAnchors[0].revision.draftVersion, 2);
  assert.equal(result.context.intent, "discussion");
  assert.equal(result.context.selectedReviewBlockId, undefined);
});

test("change-request anchor context determines message intent and materials remain supported", () => {
  const result = composePayload("改写这里", [
    anchorContext(anchor, "change-request"),
    { kind: "material", id: "material-1", title: "参考" },
  ]);
  assert.deepEqual(result.context, {
    intent: "change-request",
    sourceAnchors: [anchor],
    selectedMaterialIds: ["material-1"],
  });
});
