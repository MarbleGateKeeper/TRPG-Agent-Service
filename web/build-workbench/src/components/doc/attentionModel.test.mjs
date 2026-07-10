import assert from "node:assert/strict";
import test from "node:test";

const choiceItem = {
  id: "content-block:difficulty-candidates",
  type: "choice",
  title: "难度预设",
  summary: "选择玩家面对的压力。",
  action: "choose",
  sourceRef: {
    id: "content-block:difficulty-candidates",
    sourceKind: "content-block",
    sourceId: "difficulty-candidates",
  },
  options: [
    {
      id: "standard",
      label: "Standard",
      summary: "Balanced pressure and recovery.",
      selectedOption: {
        sourceTurnId: "difficulty-candidates",
        optionId: "standard",
        label: "Standard",
      },
    },
  ],
  productType: "scenario",
};

test("choice submission carries the selected option and stable attention reference", async () => {
  const { attentionSubmission } = await import("./attentionModel.ts");

  assert.deepEqual(attentionSubmission(choiceItem, choiceItem.options[0]), {
    text: "Use Standard.",
    selectedOption: choiceItem.options[0].selectedOption,
    attentionRef: choiceItem.sourceRef,
  });
});

test("question discussion opens the composer with one pending reference", async () => {
  const { attentionDiscussion } = await import("./attentionModel.ts");
  const item = {
    ...choiceItem,
    id: "content-block:open-questions",
    type: "question",
    title: "玩家人数",
    summary: "支持多少位玩家？",
    action: "answer",
    sourceRef: {
      id: "content-block:open-questions",
      sourceKind: "content-block",
      sourceId: "open-questions",
    },
    options: undefined,
  };

  assert.deepEqual(attentionDiscussion(item), {
    attentionRef: item.sourceRef,
    title: "玩家人数",
  });
});

test("confirmation submission uses the normalized item and attention reference", async () => {
  const { attentionSubmission } = await import("./attentionModel.ts");
  const item = {
    ...choiceItem,
    id: "agenda:rules-track",
    type: "confirmation",
    title: "规则两轨",
    summary: "默认采用轻规则自由叙事。",
    action: "confirm",
    sourceRef: { id: "agenda:rules-track", sourceKind: "agenda", sourceId: "rules-track" },
    options: undefined,
  };

  assert.deepEqual(attentionSubmission(item), {
    text: "我确认《规则两轨》按当前默认执行。",
    attentionRef: item.sourceRef,
  });
});

test("review action returns the review block id, decision, and attention reference", async () => {
  const { attentionReviewAction } = await import("./attentionModel.ts");
  const item = {
    ...choiceItem,
    id: "review-block:scenario-final-review",
    type: "review",
    title: "最终审阅",
    action: "review",
    sourceRef: {
      id: "review-block:scenario-final-review",
      sourceKind: "review-block",
      sourceId: "scenario-final-review",
    },
    options: undefined,
  };

  assert.deepEqual(attentionReviewAction(item, "accepted"), {
    reviewBlockId: "scenario-final-review",
    decision: "accepted",
    attentionRef: item.sourceRef,
  });
});

test("invalid action combinations fail instead of dropping source context", async () => {
  const { attentionSubmission, attentionReviewAction } = await import("./attentionModel.ts");

  assert.throws(() => attentionSubmission(choiceItem), /requires an option/);
  assert.throws(() => attentionReviewAction(choiceItem, "accepted"), /requires a review item/);
});

test("pending composer attention is consumed only by its accepted request", async () => {
  const { attentionRefForRequest, pendingAttentionAfterAccepted } = await import("./attentionModel.ts");
  const pending = { attentionRef: choiceItem.sourceRef, title: choiceItem.title };
  const otherRef = { id: "agenda:rules-track", sourceKind: "agenda", sourceId: "rules-track" };

  assert.deepEqual(attentionRefForRequest(undefined, pending), choiceItem.sourceRef);
  assert.deepEqual(attentionRefForRequest(otherRef, pending), otherRef);
  assert.equal(pendingAttentionAfterAccepted(pending, choiceItem.sourceRef), null);
  assert.deepEqual(pendingAttentionAfterAccepted(pending, otherRef), pending);
  assert.deepEqual(pendingAttentionAfterAccepted(pending, undefined), pending);
});
