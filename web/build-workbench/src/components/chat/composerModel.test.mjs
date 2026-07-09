import assert from "node:assert/strict";
import test from "node:test";
import { composePayload } from "./composerModel.ts";

test("composePayload keeps the first review selected and prefixes additional review contexts", () => {
  const result = composePayload("请按这些确认项继续整理。", [
    { kind: "review", id: "rev_tone", title: "基调" },
    { kind: "review", id: "rev_locations", title: "地点" },
    { kind: "section", title: "开场" },
  ]);

  assert.equal(result.context.selectedReviewBlockId, "rev_tone");
  assert.equal(result.context.selectedPatchProposalId, undefined);
  assert.equal(
    result.messageText,
    "关于章节《开场》:\n关于确认项《地点》:\n请按这些确认项继续整理。",
  );
});

test("composePayload prefixes agenda contexts without adding backend selection fields", () => {
  const result = composePayload("我想改成挂规则包。", [
    { kind: "agenda", id: "rules-track", title: "规则两轨" },
  ]);

  assert.deepEqual(result.context, { selectedMaterialIds: undefined, selectedReviewBlockId: undefined });
  assert.equal(result.messageText, "关于议程项《规则两轨》:\n我想改成挂规则包。");
});
