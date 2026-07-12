import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const multipleSet = {
  title: "难度",
  selection: { mode: "multiple", minSelections: 1, maxSelections: 3, allowCustom: true },
  options: [
    { id: "gentle", label: "温和", summary: "更宽松", impact: "适合新手" },
    { id: "standard", label: "标准", summary: "常规压力", impact: "平衡" },
  ],
};

const singleSet = {
  ...multipleSet,
  selection: { mode: "single", minSelections: 1, maxSelections: 1, allowCustom: true },
};

test("multiple candidate form counts custom text as one selection", async () => {
  const { candidateSelectionState } = await import("./candidateModel.ts");
  assert.deepEqual(candidateSelectionState(multipleSet, ["gentle", "standard"], "自定档"), {
    count: 3,
    valid: true,
    error: "",
  });
});

test("single candidate form rejects option plus custom text", async () => {
  const { candidateSelectionState } = await import("./candidateModel.ts");
  const state = candidateSelectionState(singleSet, ["gentle"], "另一个");
  assert.equal(state.valid, false);
  assert.equal(state.error, "单选只能提交一个选项或一段自定义内容");
});

test("candidate form renders decision information without hover and requires submit", async () => {
  const source = await readFile(new URL("../decisions/CandidateForm.tsx", import.meta.url), "utf8");
  assert.match(source, /option\.summary/);
  assert.match(source, /option\.impact/);
  assert.match(source, /type=\{inputType\}/);
  assert.match(source, /fieldset/);
  assert.match(source, /legend/);
  assert.match(source, /type="submit"/);
  assert.doesNotMatch(source, /title=\{option\.summary\}/);
});
