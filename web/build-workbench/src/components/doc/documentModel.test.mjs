import assert from "node:assert/strict";
import test from "node:test";
import {
  editableReviewForSection,
  fieldBlocksFromContent,
  pendingReviewsForSection,
  reviewsForSection,
  stringifySectionContent,
} from "./documentModel.ts";

const block = {
  id: "block_scene",
  productType: "scenario",
  section: "scenes.opening",
  title: "雪站开场",
  content: {
    premise: "暴雪封住观测站。",
    clues: ["裂开的电台", "雪地里的第二排脚印"],
    safety: { lines: "不描写真实自残细节" },
  },
  draftRef: { draftId: "draft_1", draftType: "scenario", version: 2 },
  sourceEventIds: [],
};

const linkedPendingReview = {
  id: "rev_pending",
  productType: "scenario",
  blockType: "scenes",
  required: true,
  status: "shown",
  draftId: "draft_1",
  draftVersion: 2,
  draftPath: ["scenes", "opening"],
  contentHash: "hash_1",
  title: "确认开场强度",
  shownEventIds: ["sev_1"],
  decisionEventIds: [],
  decisions: [],
  shownMarkdown: "暴雪封住观测站。",
};

const acceptedReview = {
  ...linkedPendingReview,
  id: "rev_accepted",
  status: "accepted",
  decisions: [{ decision: "accepted" }],
};

const unrelatedReview = {
  ...linkedPendingReview,
  id: "rev_other",
  draftPath: ["characters"],
};

test("fieldBlocksFromContent splits object content into labeled Chinese field blocks", () => {
  assert.deepEqual(fieldBlocksFromContent(block.content), [
    { label: "世界基调", text: "暴雪封住观测站。" },
    { label: "线索", text: "裂开的电台\n\n雪地里的第二排脚印" },
    { label: "安全边界", text: "正文段落：不描写真实自残细节" },
  ]);
});

test("stringifySectionContent keeps old readable stringify behavior", () => {
  assert.equal(
    stringifySectionContent(block.content),
    "世界基调：暴雪封住观测站。\n\n线索：裂开的电台\n\n雪地里的第二排脚印\n\n安全边界：正文段落：不描写真实自残细节",
  );
});

test("reviewsForSection links review blocks by draft id and dotted draft path", () => {
  assert.deepEqual(reviewsForSection(block, [unrelatedReview, linkedPendingReview]).map((review) => review.id), [
    "rev_pending",
  ]);
});

test("pendingReviewsForSection excludes terminal decision states", () => {
  assert.deepEqual(pendingReviewsForSection(block, [linkedPendingReview, acceptedReview]).map((review) => review.id), [
    "rev_pending",
  ]);
});

test("editableReviewForSection chooses the first linked non-terminal review", () => {
  assert.equal(editableReviewForSection(block, [acceptedReview, linkedPendingReview])?.id, "rev_pending");
  assert.equal(editableReviewForSection(block, [acceptedReview])?.id, undefined);
});
