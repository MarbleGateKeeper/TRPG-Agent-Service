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
  assert.deepEqual(fieldBlocksFromContent(block.content), {
    fields: [
      { label: "世界基调", text: "暴雪封住观测站。" },
      { label: "线索", text: "裂开的电台\n\n雪地里的第二排脚印" },
      { label: "安全边界", text: "lines：不描写真实自残细节" },
    ],
    backstage: [],
    structuralCollapsed: false,
  });
});

test("stringifySectionContent keeps old readable stringify behavior", () => {
  assert.equal(
    stringifySectionContent(block.content),
    "世界基调：暴雪封住观测站。\n\n线索：裂开的电台\n\n雪地里的第二排脚印\n\n安全边界：lines：不描写真实自残细节",
  );
});

test("sectionLabel knows common build sections written by the model", async () => {
  const { sectionLabel } = await import("../../copy.ts");
  assert.equal(sectionLabel("arcCandidates"), "候选骨架");
  assert.equal(sectionLabel("hardConstraints"), "硬性约束");
  assert.equal(sectionLabel("openQuestions"), "待定问题");
  assert.equal(sectionLabel("scope"), "篇幅与规模");
});

test("sectionLabel falls back to the raw key instead of a generic label", async () => {
  const { sectionLabel } = await import("../../copy.ts");
  assert.equal(sectionLabel("worldResponsePrinciple"), "worldResponsePrinciple");
  assert.notEqual(sectionLabel("someUnknownKey"), "正文段落");
});

test("sectionDisplayTitle prefers Chinese translation over backend titles", async () => {
  const { sectionDisplayTitle } = await import("./documentModel.ts");
  assert.equal(sectionDisplayTitle("arcCandidates", "arcCandidates"), "候选骨架");
  assert.equal(
    sectionDisplayTitle("worldResponsePrinciple", "worldResponsePrinciple"),
    "world Response Principle",
  );
  assert.equal(sectionDisplayTitle("scenes", "Scenes"), "场景");
});

test("sectionDisplayTitle prefers in-content Chinese title", async () => {
  const { sectionDisplayTitleFromBlock } = await import("./documentModel.ts");
  assert.equal(
    sectionDisplayTitleFromBlock({
      section: "designNotesForAuthor",
      title: "designNotesForAuthor",
      content: { title: "设计笔记", authorText: "x" },
    }),
    "设计笔记",
  );
});

test("sectionDisplayTitle falls back to camelCase splitting", async () => {
  const { humanizeKey } = await import("./documentModel.ts");
  assert.equal(humanizeKey("playerAgencyPromise"), "player Agency Promise");
});

test("fields collapse into structural details when authorText present", async () => {
  const { fieldBlocksFromContent } = await import("./documentModel.ts");
  const split = fieldBlocksFromContent({ authorText: "散文", milestoneStatus: "进行中" });
  assert.equal(split.structuralCollapsed, true);
});

test("candidateEntriesFromBlock recognizes candidate list sections", async () => {
  const { candidateEntriesFromBlock } = await import("./documentModel.ts");
  const candidateBlock = {
    ...block,
    section: "arcCandidates",
    content: [
      { id: "a", label: "观景者之路", pitch: "自由穿行战场。", bestFor: "游览感" },
      { label: "洛基的裂冠", pitch: "更强化互动。" },
    ],
  };
  const entries = candidateEntriesFromBlock(candidateBlock);
  assert.equal(entries.length, 2);
  assert.equal(entries[0].label, "观景者之路");
  assert.equal(entries[0].pitch, "自由穿行战场。");
  assert.deepEqual(entries[0].fields, [{ label: "适合谁", text: "游览感" }]);
  assert.equal(candidateEntriesFromBlock(block), null);
  assert.equal(candidateEntriesFromBlock({ ...block, section: "arcCandidates", content: [] }), null);
  assert.equal(
    candidateEntriesFromBlock({ ...block, section: "arcCandidates", content: [{ pitch: "无标签" }] }),
    null,
  );
});

test("fieldBlocksFromContent extracts authorText as manuscript prose", async () => {
  const { fieldBlocksFromContent } = await import("./documentModel.ts");
  const { authorText, fields } = fieldBlocksFromContent({
    authorText: "暴雪封住了观测站,而站里的灯还亮着。",
    premise: "机器摘要",
  });
  assert.equal(authorText, "暴雪封住了观测站,而站里的灯还亮着。");
  assert.deepEqual(fields.map((f) => f.label), ["世界基调"]);
});

test("fieldBlocksFromContent omits blank authorText", async () => {
  const { fieldBlocksFromContent } = await import("./documentModel.ts");
  const { authorText } = fieldBlocksFromContent({ authorText: "  ", premise: "x" });
  assert.equal(authorText, undefined);
});

test("fieldBlocksFromContent separates backstage fields from author-facing ones", () => {
  const content = {
    premise: "边境的雪一直下。",
    experienceProfile: { anchor: "挽歌" },
    qualityRubric: { antiGoal: "套路化" },
  };
  const { fields, backstage } = fieldBlocksFromContent(content);
  assert.deepEqual(
    fields.map((field) => field.label),
    ["世界基调"],
  );
  assert.equal(backstage.length, 2);
});

test("stringifySectionContent translates common machine enums", () => {
  assert.equal(stringifySectionContent("High"), "高");
  assert.equal(stringifySectionContent("very-high"), "极高");
  assert.equal(stringifySectionContent(true), "是");
  assert.equal(stringifySectionContent("一段正常的中文正文保持原样"), "一段正常的中文正文保持原样");
  assert.equal(stringifySectionContent("Highlander"), "Highlander");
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

test("reviewActionModel explains stale reviews and exposes one-step reconfirmation", async () => {
  const { reviewActionModel } = await import("./documentModel.ts");
  const action = reviewActionModel({
    ...linkedPendingReview,
    status: "accepted",
    shownDraftVersion: 1,
    draftVersion: 2,
    shownContentHash: "hash_old",
    contentHash: "hash_new",
  });

  assert.equal(action.stale, true);
  assert.equal(action.notice, "内容在你确认后被织机更新过,请重新过目");
  assert.equal(action.acceptLabel, "查看并重新确认");
  assert.equal(action.acceptDecision, "accepted");
});
