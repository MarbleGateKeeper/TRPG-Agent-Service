import assert from "node:assert/strict";
import test from "node:test";

const anchor = {
  productType: "scenario",
  sourceKind: "draft-content",
  sourceKey: "scenario:active-draft",
  semanticId: "beat-arrival",
  jsonPointer: "/beats/0",
  revision: { sourceRecordId: "draft-1", draftVersion: 1, contentHash: "a".repeat(64) },
};

test("anchor identity ignores revision but preserves logical target", async () => {
  const { anchorIdentity } = await import("./anchorModel.ts");
  assert.equal(
    anchorIdentity(anchor),
    anchorIdentity({ ...anchor, revision: { contentHash: "b".repeat(64), draftVersion: 2 } }),
  );
  assert.notEqual(anchorIdentity(anchor), anchorIdentity({ ...anchor, semanticId: "beat-vault" }));
});

test("text selection captures exact prefix and suffix", async () => {
  const { textSelectionAnchor } = await import("./anchorModel.ts");
  const result = textSelectionAnchor(anchor, "before selected after", 7, 15);
  assert.deepEqual(result.textAnchor, { exact: "selected", prefix: "before ", suffix: " after" });
  assert.throws(() => textSelectionAnchor(anchor, "nothing", 2, 2), /anchor_selection_empty/);
});

test("DOM selection anchors retain the base target and bounded range context", async () => {
  const { domSelectionAnchor } = await import("./anchorModel.ts");
  const result = domSelectionAnchor(
    { ...anchor, lineAnchor: { startLine: 2, endLine: 2, exact: "old" } },
    "selected text",
    `start-${"p".repeat(60)}`,
    `${"s".repeat(60)}-end`,
  );

  assert.equal(result.productType, anchor.productType);
  assert.equal(result.semanticId, anchor.semanticId);
  assert.equal(result.revision.contentHash, anchor.revision.contentHash);
  assert.deepEqual(result.textAnchor, {
    exact: "selected text",
    prefix: "p".repeat(48),
    suffix: "s".repeat(48),
  });
  assert.equal(result.lineAnchor, undefined);
  assert.throws(() => domSelectionAnchor(anchor, "   ", "before", "after"), /anchor_selection_empty/);
});

test("line and structured constructors retain precise target identity", async () => {
  const { fieldAnchor, lineSelectionAnchor, pointerAnchor } = await import("./anchorModel.ts");
  assert.equal(fieldAnchor(anchor, "failureForward").jsonPointer, "/beats/0/failureForward");
  assert.equal(pointerAnchor(anchor, "/properties/request").jsonPointer, "/properties/request");
  assert.deepEqual(lineSelectionAnchor(anchor, ["alpha", "beta", "gamma"], 2, 3).lineAnchor, {
    startLine: 2,
    endLine: 3,
    exact: "beta\ngamma",
  });
});

test("merge anchors deduplicates logical targets, keeps newest revision, and limits eight", async () => {
  const { mergeAnchors } = await import("./anchorModel.ts");
  const newer = { ...anchor, revision: { contentHash: "b".repeat(64), draftVersion: 2 } };
  assert.deepEqual(mergeAnchors([anchor], newer), [newer]);
  let current = [];
  for (let index = 0; index < 10; index += 1) {
    current = mergeAnchors(current, { ...anchor, semanticId: `beat-${index}` });
  }
  assert.equal(current.length, 8);
  assert.equal(current.at(-1).semanticId, "beat-7");
});

test("exact edit request uses source anchor and expected content hash", async () => {
  const { anchoredEditRequest } = await import("./anchorModel.ts");
  assert.deepEqual(anchoredEditRequest(anchor, " rewritten "), {
    sourceAnchor: anchor,
    authorEditedText: "rewritten",
    expectedContentHash: "a".repeat(64),
  });
});
