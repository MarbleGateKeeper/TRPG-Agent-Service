import assert from "node:assert/strict";
import test from "node:test";

test("field labels resolve content title, dictionary, then humanize", async () => {
  const { fieldLabel, isTechnicalField } = await import("./copy.ts");

  assert.equal(typeof fieldLabel, "function", "fieldLabel should be exported");
  assert.equal(typeof isTechnicalField, "function", "isTechnicalField should be exported");
  assert.equal(fieldLabel("anything", { title: "自带标题" }), "自带标题");
  assert.equal(fieldLabel("cast", { name: "守夜人" }), "守夜人");
  assert.equal(fieldLabel("custom", { label: "自带标签" }), "自带标签");
  assert.equal(fieldLabel("playableDetail"), "游玩细节");
  assert.equal(fieldLabel("failureForward"), "失败推进");
  assert.equal(fieldLabel("authorText"), "正文");
  assert.equal(fieldLabel("someUnknownKey"), "Some Unknown Key");
  assert.equal(isTechnicalField("id"), true);
  assert.equal(isTechnicalField("semanticId"), true);
  assert.equal(isTechnicalField("contentHash"), true);
  assert.equal(isTechnicalField("stakes"), false);
});

test("technical field registry contains the complete reading-mode exclusion set", async () => {
  const { TECHNICAL_FIELD_KEYS } = await import("./copy.ts");
  assert.deepEqual(
    [...TECHNICAL_FIELD_KEYS],
    [
      "id",
      "semanticId",
      "memberId",
      "jsonPointer",
      "contentHash",
      "revision",
      "version",
      "schema",
      "schemaVersion",
      "sourceEventIds",
      "sourceKey",
      "sourceKind",
    ],
  );
});
